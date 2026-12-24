"""Optional Gemini Interactions API helper for multimodal clip analysis and long-VOD segmentation.

Requires:
  pip install google-genai pydantic
  export GEMINI_API_KEY=...

Modes:
  clip     Upload an MP4 clip + audio context and extract structured bilingual
           utterances, speaker roles, and on-screen text notes as JSON.
  segment  Split a long concert/stream MP3 into overlapping 15-min chunks and
           identify songs, medleys, VCRs, talk breaks, and timestamps concurrently.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import json
import os
import re
import subprocess
import time
from pathlib import Path

from _common import fmt_hms, load_config, resolve_bin


def extract_json_block(text: str) -> dict:
    s = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", s, re.S)
    if m:
        s = m.group(1)
    else:
        i = s.find("{")
        j = s.rfind("}")
        if i != -1 and j != -1 and j > i:
            s = s[i : j + 1]
    return json.loads(s)


def run_clip_mode(args: argparse.Namespace) -> None:
    from google import genai
    from pydantic import BaseModel, Field

    class Utterance(BaseModel):
        start_sec: float = Field(description="Start time in seconds (0.1s precision)")
        end_sec: float = Field(description="End time in seconds (0.1s precision)")
        speaker: str = Field(description="Speaker role (streamer, TTS/donation, collab guest, system)")
        source_verbatim: str = Field(description="Exact spoken Korean/Japanese/English words or SFX note")
        zh_literal: str = Field(description="Literal Chinese translation")
        zh_subtitle: str = Field(description="Natural, concise Chinese subtitle for Bilibili viewers")
        visual_context: str = Field(description="Relevant chat/UI/canvas text or expression at this moment")

    class ClipAnalysis(BaseModel):
        clip_id: str
        summary_zh: str
        on_screen_text_zh: str
        aspect_notes: str
        utterances: list[Utterance]

    video_path = Path(args.input)
    out_json = Path(args.out)
    out_json.parent.mkdir(parents=True, exist_ok=True)

    client = genai.Client()
    model = args.model or os.environ.get("GEMINI_MODEL", "gemini-4-carbon")
    print(f"Uploading {video_path.name} to Gemini Files API...", flush=True)
    vfile = client.files.upload(file=str(video_path), config={"mime_type": "video/mp4"})
    while not vfile.state or vfile.state.name != "ACTIVE":
        time.sleep(2)
        vfile = client.files.get(name=vfile.name)

    extra_ctx = ""
    if args.transcript and Path(args.transcript).exists():
        extra_ctx = "\n\nASR draft transcript (for reference, fix errors by ear):\n" + Path(args.transcript).read_text(encoding="utf-8")

    prompt = (
        f"You are an experienced Korean/Japanese VTuber clip translator (subtitle editor).\n"
        f"Clip ID: {args.clip_id or video_path.stem}\n"
        f"Original title: {args.orig_title or '(unknown)'}\n"
        "Inspect both video frames (live chat, game UI, paint canvas, expressions) and audio "
        "(tone, pauses, laughter, TTS donations, sound effects). "
        "Output accurate 0.1s utterances distinguishing streamer vs TTS/donations vs collab guests, "
        "translate idioms/memes naturally without machine-translation phrasing, and list key on-screen text."
        + extra_ctx
    )

    resp = client.interactions.create(
        model=model,
        input=[
            {"type": "video", "uri": vfile.uri, "mime_type": vfile.mime_type},
            {"type": "text", "text": prompt},
        ],
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": ClipAnalysis.model_json_schema(),
        },
        store=False,
    )
    analysis = ClipAnalysis.model_validate_json(resp.output_text)
    out_json.write_text(analysis.model_dump_json(indent=2), encoding="utf-8")
    print(f"Saved {len(analysis.utterances)} utterances -> {out_json}")


def run_segment_mode(args: argparse.Namespace) -> None:
    from google import genai

    cfg = load_config(args.config)
    ffmpeg_bin = resolve_bin(None, "FFMPEG_BIN", cfg, "ffmpeg", "ffmpeg")
    ffprobe_bin = resolve_bin(None, "FFPROBE_BIN", cfg, "ffprobe", "ffprobe")

    src_mp3 = Path(args.input)
    out_dir = Path(args.out)
    chunk_dir = out_dir / "chunks"
    seg_dir = out_dir / "segments"
    chunk_dir.mkdir(parents=True, exist_ok=True)
    seg_dir.mkdir(parents=True, exist_ok=True)

    total_sec = float(
        subprocess.check_output(
            [ffprobe_bin, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src_mp3)],
            text=True,
        ).strip()
    )
    stride = args.stride_sec
    overlap = args.overlap_sec

    chunks = []
    idx = 0
    start = 0.0
    while start < total_sec:
        end = min(total_sec, start + stride + overlap)
        cpath = chunk_dir / f"chunk_{idx:02d}_{int(start)}_{int(end)}.mp3"
        if not cpath.exists() or cpath.stat().st_size < 10_000:
            subprocess.run(
                [ffmpeg_bin, "-y", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(src_mp3), "-c:a", "copy", str(cpath)],
                check=True,
            )
        chunks.append((idx, start, end, cpath))
        if end >= total_sec:
            break
        start += stride
        idx += 1

    model = args.model or os.environ.get("GEMINI_SEGMENT_MODEL", "gemini-4-hydrogen")
    prompt = (
        "Listen carefully to this livestream/concert audio chunk and return ONLY valid JSON:\n"
        '{"segments": [{"start_sec": <num>, "end_sec": <num>, '
        '"type": "waiting_bgm|talk|song|medley_part|vcr|announcement|ending_credits", '
        '"title": "...", "original_artist": "...", "language": "ko|ja|en|mixed|instrumental", '
        '"first_lyric_or_phrase": "...", "notes": "..."}]}\n'
        "Split every song in a medley separately and mark song start/end within 1-2 seconds."
    )

    def analyze_chunk(item: tuple[int, float, float, Path]) -> Path:
        cidx, cs, ce, cpath = item
        out_json = seg_dir / f"chunk_{cidx:02d}.json"
        if out_json.exists():
            return out_json
        client = genai.Client(http_options={"timeout": 240_000})
        audio_b64 = base64.b64encode(cpath.read_bytes()).decode("ascii")
        for attempt in range(1, 4):
            try:
                res = client.interactions.create(
                    model=model,
                    input=[
                        {"type": "audio", "mime_type": "audio/mp3", "data": audio_b64},
                        {"type": "text", "text": f"{prompt}\nChunk offset: {fmt_hms(cs)} (length {ce - cs:.1f}s)."},
                    ],
                    store=False,
                )
                parsed = extract_json_block(res.output_text or "")
                parsed["chunk_idx"] = cidx
                parsed["global_offset_sec"] = cs
                for seg in parsed.get("segments") or []:
                    seg["global_start_sec"] = round(cs + float(seg.get("start_sec", 0)), 2)
                    seg["global_end_sec"] = round(cs + float(seg.get("end_sec", 0)), 2)
                out_json.write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
                print(f"[chunk {cidx:02d}] OK ({len(parsed.get('segments') or [])} segs)", flush=True)
                return out_json
            except Exception as exc:
                print(f"[chunk {cidx:02d}] attempt {attempt} error: {exc}", flush=True)
                if attempt == 3:
                    raise
                time.sleep(3 * attempt)
        return out_json

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        list(ex.map(analyze_chunk, chunks))

    merged = []
    for cidx, _, _, _ in chunks:
        data = json.loads((seg_dir / f"chunk_{cidx:02d}.json").read_text(encoding="utf-8"))
        for seg in data.get("segments") or []:
            seg["global_start"] = fmt_hms(seg["global_start_sec"])
            seg["global_end"] = fmt_hms(seg["global_end_sec"])
            merged.append(seg)
    merged.sort(key=lambda x: x["global_start_sec"])
    out_all = out_dir / "all_segments_raw.json"
    out_all.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Merged {len(merged)} segment(s) -> {out_all}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Optional Gemini multimodal clip analyzer & concert segmenter.")
    sub = ap.add_subparsers(dest="mode", required=True)

    p_clip = sub.add_parser("clip", help="Analyze a short video clip into structured utterances")
    p_clip.add_argument("--input", required=True, help="MP4 video path")
    p_clip.add_argument("--out", required=True, help="Output JSON path")
    p_clip.add_argument("--clip-id", default="", help="Optional clip ID")
    p_clip.add_argument("--orig-title", default="", help="Optional original Korean/Japanese title")
    p_clip.add_argument("--transcript", default="", help="Optional draft Whisper transcript path")
    p_clip.add_argument("--model", default="", help="Override Gemini model name (env: GEMINI_MODEL)")

    p_seg = sub.add_parser("segment", help="Segment a long audio MP3 into overlapping chunks")
    p_seg.add_argument("--input", required=True, help="Input MP3 path")
    p_seg.add_argument("--out", required=True, help="Output directory")
    p_seg.add_argument("--stride-sec", type=int, default=900, help="Chunk stride in seconds (default 900 = 15m)")
    p_seg.add_argument("--overlap-sec", type=int, default=60, help="Overlap in seconds (default 60 = 1m)")
    p_seg.add_argument("--workers", type=int, default=4, help="Concurrent API calls")
    p_seg.add_argument("--model", default="", help="Override Gemini model name (env: GEMINI_SEGMENT_MODEL)")
    p_seg.add_argument("--config", default=None, help="Path to config.json")

    args = ap.parse_args()
    if args.mode == "clip":
        run_clip_mode(args)
    else:
        run_segment_mode(args)


if __name__ == "__main__":
    main()
