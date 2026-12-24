"""Chunked local faster-whisper transcriber with checkpointing and anti-loop settings.

Key lessons learned:
  - Always disable `condition_on_previous_text=False` to prevent hallucination loops.
  - Set `vad_filter=False` on music/singing streams so quiet intros aren't dropped.
  - Write JSONL checkpoints after every chunk so multi-hour concerts resume cleanly.
  - Optionally pass `--glossary config/glossary.json` to bias proper nouns via initial_prompt.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from _common import fmt_hms, load_config, resolve_path, setup_cuda_dlls


def build_initial_prompt(glossary_path: str | None, base_prompt: str) -> str:
    terms: list[str] = []
    if base_prompt.strip():
        terms.append(base_prompt.strip())
    if glossary_path:
        p = Path(glossary_path)
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            terms.extend(str(t).strip() for t in data.get("whisper_initial_prompt_terms") or [] if str(t).strip())
    return ", ".join(terms)


def load_windows(candidates_json: str | None, total_sec: float, pad_sec: float) -> list[tuple[int, float, float]]:
    if not candidates_json:
        return [(0, 0.0, total_sec)]
    data = json.loads(Path(candidates_json).read_text(encoding="utf-8"))
    cands = data.get("candidates") or []
    if not cands:
        return [(0, 0.0, total_sec)]
    merged: list[list[float]] = []
    for c in cands:
        s = max(0.0, float(c["start_sec"]) - pad_sec)
        e = min(total_sec, float(c["end_sec"]) + pad_sec)
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(i + 1, s, e) for i, (s, e) in enumerate(merged)]


def main() -> None:
    ap = argparse.ArgumentParser(description="Chunked faster-whisper transcriber with JSONL checkpointing.")
    ap.add_argument("--wav", required=True, help="Input 16kHz mono WAV path")
    ap.add_argument("--out-dir", required=True, help="Output directory for JSON/TXT/checkpoint")
    ap.add_argument("--language", default=None, help="Force language (e.g. ko, ja, en); omit for auto-detect")
    ap.add_argument("--model-dir", default=None, help="Override faster-whisper model directory")
    ap.add_argument("--device", default=None, help="cuda or cpu")
    ap.add_argument("--compute-type", default=None, help="float16 (CUDA) or int8 (CPU)")
    ap.add_argument("--chunk-sec", type=int, default=None, help="Chunk duration in seconds (default 180)")
    ap.add_argument("--beam-size", type=int, default=None, help="Beam size (default 5)")
    ap.add_argument("--candidates", default=None, help="Optional dsp_candidates.json to transcribe only music windows")
    ap.add_argument("--pad-sec", type=float, default=35.0, help="Padding around candidate windows (sec)")
    ap.add_argument("--glossary", default=None, help="Optional glossary.json for proper-noun initial_prompt")
    ap.add_argument("--word-timestamps", action="store_true", help="Include word-level timestamps")
    ap.add_argument("--config", default=None, help="Path to config.json")
    args = ap.parse_args()

    cfg = load_config(args.config)
    wcfg = cfg.get("whisper") or {}
    model_dir = resolve_path(args.model_dir, "WHISPER_MODEL_DIR", cfg, "whisper_model_dir")
    nvidia_dir = resolve_path(None, "NVIDIA_SITE_PACKAGES", cfg, "nvidia_site_packages")
    device = args.device or wcfg.get("device", "cuda")
    compute_type = args.compute_type or wcfg.get("compute_type", "float16")
    chunk_sec = args.chunk_sec or int(wcfg.get("chunk_seconds", 180))
    beam_size = args.beam_size or int(wcfg.get("beam_size", 5))
    prompt = build_initial_prompt(args.glossary, wcfg.get("initial_prompt", ""))

    if device == "cuda":
        setup_cuda_dlls(nvidia_dir)

    import soundfile as sf
    from faster_whisper import WhisperModel

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ckpt = out_dir / "whisper_chunks.jsonl"

    done_keys: set[str] = set()
    if ckpt.exists():
        for ln in ckpt.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                try:
                    done_keys.add(json.loads(ln)["key"])
                except Exception:
                    pass

    audio, sr = sf.read(args.wav, dtype="float32")
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    if sr != 16000:
        raise ValueError(f"Expected 16kHz WAV, got {sr}Hz")
    total_sec = len(audio) / sr
    windows = load_windows(args.candidates, total_sec, args.pad_sec)

    print(f"Loading faster-whisper model from {model_dir} ({device}/{compute_type})...", flush=True)
    t0 = time.time()
    model = WhisperModel(model_dir, device=device, compute_type=compute_type)
    print(f"Loaded in {time.time() - t0:.1f}s | audio={fmt_hms(total_sec)} | windows={len(windows)}", flush=True)

    with ckpt.open("a", encoding="utf-8") as fout:
        for widx, ws, we in windows:
            cur = ws
            sub = 0
            while cur < we:
                nxt = min(we, cur + chunk_sec)
                key = f"w{widx}_c{sub}_{int(cur)}_{int(nxt)}"
                sub += 1
                if key in done_keys:
                    cur = nxt
                    continue
                chunk = audio[int(cur * sr) : int(nxt * sr)]
                tc = time.time()
                segments, info = model.transcribe(
                    chunk,
                    language=args.language,
                    beam_size=beam_size,
                    vad_filter=False,
                    condition_on_previous_text=False,
                    word_timestamps=args.word_timestamps,
                    initial_prompt=prompt or None,
                    no_speech_threshold=0.65,
                    log_prob_threshold=-1.2,
                    compression_ratio_threshold=2.2,
                    temperature=(0.0, 0.2, 0.4),
                )
                rows = []
                for seg in segments:
                    text = seg.text.strip()
                    if not text:
                        continue
                    item: dict = {
                        "start": round(cur + seg.start, 2),
                        "end": round(cur + seg.end, 2),
                        "lang": info.language,
                        "text": text,
                        "avg_logprob": round(float(seg.avg_logprob), 3),
                        "no_speech_prob": round(float(seg.no_speech_prob), 3),
                    }
                    if args.word_timestamps and seg.words:
                        item["words"] = [
                            {"start": round(cur + w.start, 2), "end": round(cur + w.end, 2), "word": w.word}
                            for w in seg.words
                        ]
                    rows.append(item)
                fout.write(json.dumps({"key": key, "start": cur, "end": nxt, "segments": rows}, ensure_ascii=False) + "\n")
                fout.flush()
                dt = time.time() - tc
                print(f"  [{key}] {fmt_hms(cur)}-{fmt_hms(nxt)} | {len(rows):3d} segs | {dt:.1f}s ({(nxt-cur)/max(0.01,dt):.1f}x RT)", flush=True)
                cur = nxt

    all_segs = []
    for ln in ckpt.read_text(encoding="utf-8").splitlines():
        if ln.strip():
            all_segs.extend(json.loads(ln).get("segments") or [])
    all_segs.sort(key=lambda x: x["start"])
    (out_dir / "whisper_segments.json").write_text(json.dumps(all_segs, ensure_ascii=False, indent=1), encoding="utf-8")
    txt_lines = [f"[{fmt_hms(s['start'])} -> {fmt_hms(s['end'])}] ({s.get('lang', '?')}) {s['text']}" for s in all_segs]
    (out_dir / "whisper_transcript.txt").write_text("\n".join(txt_lines), encoding="utf-8")
    print(f"Done. Wrote {len(all_segs)} segments to {out_dir}", flush=True)


if __name__ == "__main__":
    main()
