"""Adaptive audio DSP singing detector and optional live segment watcher.

Modes:
  1. File scan (default): Extract 16kHz WAV, compute per-second RMS dB, sub-second
     dynamics (std/min), bass/mid ratio, and spectral flatness; smooth with a 7s
     rolling majority window and emit candidate singing regions (`dsp_candidates.json`
     and `dsp_summary.txt`).
  2. Live watcher (`--watch-dir`): Poll `part_*.csv` produced by `soop_live_record.py`
     to check vertical 9:16 pillarbox framing, motion score, audio music ratio,
     generate 4x3 contact sheets, and optionally run local faster-whisper.

Key lesson learned: Do NOT reject high spectral flatness (>0.32). Heavy livestream
reverb and cymbals routinely sit at 0.45-0.58 during loud singing passages.
"""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import time
from datetime import datetime
from pathlib import Path

from _common import CST, fmt_hms, load_config, log_line, resolve_bin, setup_cuda_dlls


def extract_wav_16k(source: Path, wav_path: Path, ffmpeg_bin: str) -> Path:
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    if wav_path.exists() and wav_path.stat().st_size > 10_000:
        return wav_path
    subprocess.run(
        [
            ffmpeg_bin, "-hide_banner", "-loglevel", "warning", "-y",
            "-i", str(source),
            "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
            str(wav_path),
        ],
        check=True,
    )
    return wav_path


def compute_dsp_profile(wav_path: Path, min_dur_sec: float = 45.0, merge_gap_sec: float = 12.0) -> dict:
    import numpy as np
    import soundfile as sf

    audio, sr = sf.read(str(wav_path), dtype="float32")
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    if sr != 16000:
        raise ValueError(f"Expected 16kHz audio, got {sr}Hz")

    total_sec = len(audio) / sr
    n_sec = int(total_sec)
    if n_sec < 2:
        return {"duration_sec": round(total_sec, 2), "n_sec": n_sec, "candidates": []}

    trimmed = audio[: n_sec * sr].reshape(n_sec, sr)
    rms = np.sqrt(np.mean(trimmed * trimmed, axis=1) + 1e-12)
    rms_db = 20.0 * np.log10(rms + 1e-12)

    sub = trimmed.reshape(n_sec, 10, sr // 10)
    sub_rms_db = 20.0 * np.log10(np.sqrt(np.mean(sub * sub, axis=2) + 1e-12) + 1e-12)
    sub_std = np.std(sub_rms_db, axis=1)
    sub_min_db = np.min(sub_rms_db, axis=1)

    spec = np.abs(np.fft.rfft(trimmed * np.hanning(sr), axis=1)) + 1e-12
    freqs = np.fft.rfftfreq(sr, 1.0 / sr)
    low_band = np.mean(spec[:, (freqs >= 60) & (freqs < 300)], axis=1)
    mid_band = np.mean(spec[:, (freqs >= 300) & (freqs < 2500)], axis=1)
    bass_ratio = low_band / (mid_band + 1e-12)

    band_spec = spec[:, (freqs >= 100) & (freqs < 7000)]
    spec_flat = np.exp(np.mean(np.log(band_spec), axis=1)) / (np.mean(band_spec, axis=1) + 1e-12)

    active_db = rms_db[rms_db > -55]
    p25_db = float(np.percentile(active_db, 25)) if len(active_db) else -38.0
    p50_db = float(np.percentile(active_db, 50)) if len(active_db) else -30.0
    p80_db = float(np.percentile(active_db, 80)) if len(active_db) else -18.0
    if (p80_db - p25_db) >= 10.0:
        music_floor_db = p25_db + 0.45 * (p80_db - p25_db)
    else:
        music_floor_db = p50_db - 2.0
    music_floor_db = float(np.clip(music_floor_db, -34.0, -18.0))

    # Do NOT filter out high spec_flat: livestream reverb/cymbals often exceed 0.45.
    is_loud = rms_db >= music_floor_db
    is_sustained = (sub_std <= 8.5) | (sub_min_db >= music_floor_db - 12.0)
    raw_music = (is_loud & is_sustained).astype(np.int32)
    smoothed = np.convolve(raw_music, np.ones(7, dtype=np.int32), mode="same") >= 4

    regions: list[list[int]] = []
    in_reg = False
    start = 0
    for i, val in enumerate(smoothed):
        if val and not in_reg:
            start = i
            in_reg = True
        elif not val and in_reg:
            regions.append([start, i])
            in_reg = False
    if in_reg:
        regions.append([start, n_sec])

    merged: list[list[int]] = []
    for s, e in regions:
        if merged and (s - merged[-1][1]) <= merge_gap_sec:
            merged[-1][1] = e
        else:
            merged.append([s, e])

    candidates = []
    for s, e in merged:
        dur = e - s
        if dur < min_dur_sec:
            continue
        sl = slice(s, e)
        candidates.append(
            {
                "idx": len(candidates) + 1,
                "start_sec": float(s),
                "end_sec": float(e),
                "duration_sec": float(dur),
                "start_hms": fmt_hms(s),
                "end_hms": fmt_hms(e),
                "median_rms_db": round(float(np.median(rms_db[sl])), 2),
                "median_sub_std": round(float(np.median(sub_std[sl])), 2),
                "median_bass_ratio": round(float(np.median(bass_ratio[sl])), 3),
                "median_spec_flat": round(float(np.median(spec_flat[sl])), 4),
            }
        )

    minute_rows = []
    for m in range(0, n_sec, 60):
        sl = slice(m, min(n_sec, m + 60))
        mr = float(np.median(rms_db[sl]))
        ms = float(np.median(sub_std[sl]))
        mb = float(np.median(bass_ratio[sl]))
        mf = float(np.median(spec_flat[sl]))
        mp = float(np.mean(smoothed[sl]) * 100.0)
        tag = "SILENCE" if mr < -45 else ("MUSIC" if mp >= 55 else ("MIX" if mp >= 25 else "TALK/QUIET"))
        minute_rows.append(f"{fmt_hms(m)[:8]}  | {mr:6.1f} | {ms:7.2f} | {mb:8.2f} | {mf:6.3f} | {mp:5.0f}% | {tag}")

    return {
        "duration_sec": round(total_sec, 2),
        "n_sec": n_sec,
        "p25_db": round(p25_db, 2),
        "p50_db": round(p50_db, 2),
        "p80_db": round(p80_db, 2),
        "music_floor_db": round(music_floor_db, 2),
        "candidates": candidates,
        "minute_table": minute_rows,
        "rms_db": np.round(rms_db, 2).tolist(),
        "sub_std": np.round(sub_std, 2).tolist(),
        "bass_ratio": np.round(bass_ratio, 3).tolist(),
        "spec_flat": np.round(spec_flat, 4).tolist(),
    }


def analyze_video_segment(ts_path: Path, ffmpeg_bin: str) -> dict:
    import numpy as np

    w, h = 320, 180
    res = subprocess.run(
        [
            ffmpeg_bin, "-hide_banner", "-loglevel", "error",
            "-i", str(ts_path),
            "-vf", f"fps=0.5,scale={w}:{h}",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
        ],
        capture_output=True,
        timeout=60,
    )
    frame_size = w * h * 3
    n_frames = len(res.stdout) // frame_size
    if n_frames == 0:
        return {"n_frames": 0, "pillarbox_frac": 0.0, "motion_mean": 0.0, "decode_errs": len(res.stderr.splitlines())}
    frames = np.frombuffer(res.stdout[: n_frames * frame_size], dtype=np.uint8).reshape(n_frames, h, w, 3)
    left_bar = frames[:, 36:, :80, :].mean(axis=(1, 2, 3))
    right_bar = frames[:, 36:, 240:, :].mean(axis=(1, 2, 3))
    center = frames[:, 36:, 110:210, :].mean(axis=(1, 2, 3))
    pillarbox_frac = float(np.mean((left_bar < 12.0) & (right_bar < 12.0) & (center > 20.0)))
    motion_mean = float(np.abs(frames[1:, :, 60:260, :].astype(np.float32) - frames[:-1, :, 60:260, :].astype(np.float32)).mean()) if n_frames > 1 else 0.0
    errs = [ln for ln in res.stderr.decode("utf-8", errors="replace").splitlines() if ln.strip()]
    return {"n_frames": int(n_frames), "pillarbox_frac": round(pillarbox_frac, 3), "motion_mean": round(motion_mean, 2), "decode_errs": len(errs)}


def watch_live_segments(root: Path, cfg: dict, enable_whisper: bool) -> None:
    ffmpeg_bin = resolve_bin(None, "FFMPEG_BIN", cfg, "ffmpeg", "ffmpeg")
    raw_dir = root / "tmp" / "raw"
    tmp_audio = root / "tmp" / "seg_audio"
    sheets_dir = root / "tmp" / "sheets"
    tmp_audio.mkdir(parents=True, exist_ok=True)
    sheets_dir.mkdir(parents=True, exist_ok=True)
    log_file = root / "tmp" / "live_monitor.log"
    index_file = root / "tmp" / "live_index.jsonl"
    meta_path = root / "recording_meta_mt.json"

    done: set[str] = set()
    if index_file.exists():
        for ln in index_file.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                try:
                    done.add(json.loads(ln)["segment"])
                except Exception:
                    pass

    whisper_model = None
    model_dir = (cfg.get("paths") or {}).get("whisper_model_dir") or ""
    nvidia_dir = (cfg.get("paths") or {}).get("nvidia_site_packages") or ""

    log_line(f"Watching CSV segments under {raw_dir} (already indexed: {len(done)})", log_file)
    while True:
        segs: list[tuple[str, float, float]] = []
        for csv_path in sorted(raw_dir.glob("part_*.csv")):
            with csv_path.open("r", encoding="utf-8", errors="replace") as f:
                for row in csv.reader(f):
                    if len(row) >= 3 and row[0].endswith(".ts"):
                        try:
                            segs.append((row[0].strip(), float(row[1]), float(row[2])))
                        except ValueError:
                            segs.append((row[0].strip(), 0.0, 0.0))

        pending = [(n, s, e) for (n, s, e) in segs if n not in done and (raw_dir / n).exists()]
        for name, csv_st, csv_en in pending:
            ts_path = raw_dir / name
            vinfo = analyze_video_segment(ts_path, ffmpeg_bin)
            wav_path = tmp_audio / f"{ts_path.stem}.wav"
            extract_wav_16k(ts_path, wav_path, ffmpeg_bin)
            profile = compute_dsp_profile(wav_path, min_dur_sec=10.0) if wav_path.exists() else {}
            transcript = ""
            if enable_whisper and wav_path.exists() and model_dir:
                try:
                    import soundfile as sf

                    if whisper_model is None:
                        setup_cuda_dlls(nvidia_dir)
                        from faster_whisper import WhisperModel
                        wcfg = cfg.get("whisper") or {}
                        whisper_model = WhisperModel(model_dir, device=wcfg.get("device", "cuda"), compute_type=wcfg.get("compute_type", "float16"))
                    audio, _ = sf.read(str(wav_path), dtype="float32")
                    wsegs, _ = whisper_model.transcribe(audio, beam_size=3, vad_filter=True, condition_on_previous_text=False)
                    transcript = " / ".join(ws.text.strip() for ws in wsegs if ws.text.strip())
                except Exception as exc:
                    transcript = f"[whisper_err: {exc}]"
            wav_path.unlink(missing_ok=True)

            sheet_path = sheets_dir / f"{ts_path.stem}.jpg"
            subprocess.run(
                [ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y", "-i", str(ts_path), "-vf", "fps=0.1,scale=480:-1,tile=4x3", "-frames:v", "1", "-q:v", "4", str(sheet_path)],
                timeout=45,
                check=False,
            )
            tags = []
            if vinfo.get("pillarbox_frac", 0) >= 0.4:
                tags.append("VERTICAL_9x16")
            if profile.get("candidates"):
                tags.append("MUSIC")
            if vinfo.get("motion_mean", 0) >= 8.0:
                tags.append("HIGH_MOTION")

            rec = {
                "segment": name,
                "end_cst": datetime.fromtimestamp(ts_path.stat().st_mtime, CST).strftime("%H:%M:%S"),
                "csv_start": csv_st,
                "csv_end": csv_en,
                "tags": tags,
                "video": vinfo,
                "dsp_candidates": len(profile.get("candidates") or []),
                "transcript": transcript,
                "sheet": str(sheet_path),
            }
            with index_file.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            done.add(name)
            log_line(f"{name} [{','.join(tags) or 'TALK/IDLE'}] mot={vinfo.get('motion_mean')} vert={vinfo.get('pillarbox_frac')} errs={vinfo.get('decode_errs')} | {transcript[:120]}", log_file)

        if not pending and meta_path.exists():
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if meta.get("final_status", "RECORDING") != "RECORDING":
                log_line("Recorder finished and all segments indexed. Exiting watcher.", log_file)
                break
        time.sleep(10)


def main() -> None:
    ap = argparse.ArgumentParser(description="Adaptive audio DSP singing detector and live segment watcher.")
    ap.add_argument("--source", default=None, help="Input video/audio file for offline DSP scan")
    ap.add_argument("--out-dir", required=True, help="Project output directory")
    ap.add_argument("--min-dur", type=float, default=45.0, help="Minimum singing candidate duration (sec)")
    ap.add_argument("--merge-gap", type=float, default=12.0, help="Merge candidate gaps <= N sec")
    ap.add_argument("--watch-dir", action="store_true", help="Watch `<out-dir>/tmp/raw/part_*.csv` live")
    ap.add_argument("--whisper", action="store_true", help="Enable faster-whisper in live watch mode")
    ap.add_argument("--config", default=None, help="Path to config.json")
    args = ap.parse_args()

    cfg = load_config(args.config)
    out_dir = Path(args.out_dir)

    if args.watch_dir:
        watch_live_segments(out_dir, cfg, enable_whisper=args.whisper)
        return

    if not args.source:
        ap.error("--source is required when --watch-dir is not set")

    ffmpeg_bin = resolve_bin(None, "FFMPEG_BIN", cfg, "ffmpeg", "ffmpeg")
    audio_dir = out_dir / "tmp" / "audio"
    wav_path = extract_wav_16k(Path(args.source), audio_dir / "full_16k.wav", ffmpeg_bin)
    profile = compute_dsp_profile(wav_path, min_dur_sec=args.min_dur, merge_gap_sec=args.merge_gap)

    out_json = audio_dir / "dsp_candidates.json"
    out_json.write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"Duration: {profile['duration_sec']:.1f}s ({fmt_hms(profile['duration_sec'])}) | "
        f"p25={profile.get('p25_db')} p50={profile.get('p50_db')} p80={profile.get('p80_db')} floor={profile.get('music_floor_db')} dB",
        f"Candidates (>={args.min_dur:.0f}s): {len(profile['candidates'])}",
        "",
        "=== CANDIDATES ===",
    ]
    for c in profile["candidates"]:
        lines.append(
            f"  #{c['idx']:02d} {c['start_hms']} - {c['end_hms']} ({c['duration_sec']:.0f}s) | "
            f"rms={c['median_rms_db']}dB std={c['median_sub_std']} bass={c['median_bass_ratio']} flat={c['median_spec_flat']}"
        )
    lines.append("")
    lines.append("TIME      | RMS_dB | SUB_STD | BASS/MID | FLAT   | MUSIC% | TAG")
    lines.extend(profile.get("minute_table") or [])
    (audio_dir / "dsp_summary.txt").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines[: len(profile["candidates"]) + 5]), flush=True)


if __name__ == "__main__":
    main()
