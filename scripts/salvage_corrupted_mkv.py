"""Salvage playable clips from a packet-loss live MKV recording.

When a single-threaded live capture drops packets, raw MKV timestamps can jump or
freeze. This tool scans actual packet PTS gaps to export `intact_chunks.json`, then
cuts a local `-copyts -avoid_negative_ts disabled` window and splices surviving
segments with short audio fade-in/fade-out transitions.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from _common import load_config, resolve_bin


def scan_intact_chunks(ffprobe_bin: str, mkv_path: Path, max_gap_sec: float = 0.25, min_chunk_sec: float = 0.5) -> list[dict]:
    """Read video packet PTS values and group contiguous monotonic spans."""
    proc = subprocess.run(
        [
            ffprobe_bin, "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "packet=pts_time",
            "-of", "csv=p=0",
            str(mkv_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    pts_list = []
    for ln in proc.stdout.splitlines():
        s = ln.strip().strip(",")
        if not s:
            continue
        try:
            pts_list.append(float(s))
        except ValueError:
            continue
    if not pts_list:
        return []

    spans: list[tuple[float, float]] = []
    cur_s = pts_list[0]
    prev = pts_list[0]
    for t in pts_list[1:]:
        if t < prev or (t - prev) > max_gap_sec:
            if (prev - cur_s) >= min_chunk_sec:
                spans.append((cur_s, prev))
            cur_s = t
        prev = t
    if (prev - cur_s) >= min_chunk_sec:
        spans.append((cur_s, prev))

    chunks = []
    wav_cursor = 0.0
    for idx, (ms, me) in enumerate(spans, 1):
        dur = me - ms
        chunks.append(
            {
                "idx": idx,
                "mkv_s": round(ms, 3),
                "mkv_e": round(me, 3),
                "dur": round(dur, 3),
                "wav_s": round(wav_cursor, 3),
                "wav_e": round(wav_cursor + dur, 3),
            }
        )
        wav_cursor += dur
    return chunks


def salvage_range(ffmpeg_bin: str, ffprobe_bin: str, mkv_path: Path, chunks: list[dict], ws: float, we: float, out_mp4: Path, work_dir: Path) -> None:
    sub = []
    for c in chunks:
        if c["wav_e"] <= ws or c["wav_s"] >= we:
            continue
        ov_s = max(ws, c["wav_s"])
        ov_e = min(we, c["wav_e"])
        if (ov_e - ov_s) < 0.15:
            continue
        sub.append((c["mkv_s"] + (ov_s - c["wav_s"]), c["mkv_s"] + (ov_e - c["wav_s"])))
    if not sub:
        raise RuntimeError(f"No intact chunks overlap [{ws}, {we}]")

    work_dir.mkdir(parents=True, exist_ok=True)
    pad_s = max(0.0, sub[0][0] - 4.0)
    pad_e = sub[-1][1] + 4.0
    win_mkv = work_dir / "window.mkv"

    # Preserve original PTS inside the copied local window to avoid keyframe seek drift.
    subprocess.run(
        [
            ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{pad_s:.3f}", "-to", f"{pad_e:.3f}",
            "-i", str(mkv_path),
            "-copyts", "-c", "copy", "-avoid_negative_ts", "disabled",
            str(win_mkv),
        ],
        check=True,
    )

    first_pts_raw = subprocess.check_output(
        [ffprobe_bin, "-v", "error", "-select_streams", "v:0", "-read_intervals", "%+#1", "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(win_mkv)],
        text=True,
    ).strip().splitlines()[0].strip(",")
    base_pts = float(first_pts_raw)

    parts = []
    for i, (ms, me) in enumerate(sub):
        rel_s = max(0.0, ms - base_pts)
        rel_e = max(rel_s + 0.1, me - base_pts)
        dur = rel_e - rel_s
        part_mp4 = work_dir / f"seg_{i:03d}.mp4"
        fade_out = max(0.05, dur - 0.12)
        vf = f"[0:v]trim=start={rel_s:.3f}:end={rel_e:.3f},setpts=PTS-STARTPTS[v]"
        af = f"[0:a]atrim=start={rel_s:.3f}:end={rel_e:.3f},asetpts=PTS-STARTPTS,afade=t=in:st=0:d=0.06,afade=t=out:st={fade_out:.3f}:d=0.10[a]"
        subprocess.run(
            [
                ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(win_mkv),
                "-filter_complex", f"{vf};{af}",
                "-map", "[v]", "-map", "[a]",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                str(part_mp4),
            ],
            check=True,
        )
        parts.append(part_mp4)

    concat_txt = work_dir / "concat.txt"
    concat_txt.write_text("\n".join(f"file '{p}'" for p in parts) + "\n", encoding="utf-8")
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy", "-movflags", "+faststart", str(out_mp4)],
        check=True,
    )
    print(f"Salvaged {len(parts)} intact segment(s) -> {out_mp4}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Scan intact PTS spans in a packet-loss MKV and salvage ranges.")
    ap.add_argument("--mkv", required=True, help="Corrupted/packet-loss MKV path")
    ap.add_argument("--chunks-out", default=None, help="Output JSON for intact_chunks.json")
    ap.add_argument("--max-gap", type=float, default=0.25, help="Max allowed PTS jump before splitting (sec)")
    ap.add_argument("--wav-start", type=float, default=None, help="Optional surviving-WAV start time to salvage")
    ap.add_argument("--wav-end", type=float, default=None, help="Optional surviving-WAV end time to salvage")
    ap.add_argument("--out", default=None, help="Output MP4 path when salvaging a range")
    ap.add_argument("--work-dir", default=None, help="Temporary directory for intermediate segments")
    ap.add_argument("--config", default=None, help="Path to config.json")
    args = ap.parse_args()

    cfg = load_config(args.config)
    ffmpeg_bin = resolve_bin(None, "FFMPEG_BIN", cfg, "ffmpeg", "ffmpeg")
    ffprobe_bin = resolve_bin(None, "FFPROBE_BIN", cfg, "ffprobe", "ffprobe")

    mkv = Path(args.mkv)
    chunks_path = Path(args.chunks_out) if args.chunks_out else mkv.with_suffix(".intact_chunks.json")
    if chunks_path.exists() and args.wav_start is not None:
        chunks = json.loads(chunks_path.read_text(encoding="utf-8"))
    else:
        chunks = scan_intact_chunks(ffprobe_bin, mkv, max_gap_sec=args.max_gap)
        chunks_path.write_text(json.dumps(chunks, ensure_ascii=False, indent=2), encoding="utf-8")
        total = sum(c["dur"] for c in chunks)
        print(f"Found {len(chunks)} intact span(s), total surviving {total:.1f}s -> {chunks_path}")

    if args.wav_start is not None and args.wav_end is not None:
        if not args.out:
            ap.error("--out is required when specifying --wav-start/--wav-end")
        wd = Path(args.work_dir) if args.work_dir else Path(args.out).parent / "tmp_salvage"
        salvage_range(ffmpeg_bin, ffprobe_bin, mkv, chunks, args.wav_start, args.wav_end, Path(args.out), wd)


if __name__ == "__main__":
    main()
