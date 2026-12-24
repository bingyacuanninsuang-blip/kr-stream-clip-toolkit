"""Fetch CHZZK clip metadata, highest-resolution video, audio extracts, and contact sheet.

Examples:
  python scripts/chzzk_clip_fetch.py --out-dir ./workspace/clips CLIP_ID_1 CLIP_ID_2
  python scripts/chzzk_clip_fetch.py --out-dir ./workspace/clips https://chzzk.naver.com/clips/CLIP_ID_1
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

import requests

from _common import DEFAULT_UA, load_config, probe_media, resolve_bin


def extract_clip_id(raw: str) -> str:
    m = re.search(r"/clips/([A-Za-z0-9]+)", raw)
    return m.group(1) if m else raw.strip()


def fetch_clip(clip_id: str, out_root: Path, ffmpeg_bin: str, ffprobe_bin: str, ua: str, extract_media: bool = True) -> dict:
    clip_dir = out_root / clip_id
    clip_dir.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": ua}

    # Note: `/service/v1/clips/{id}` returns 404; `/detail?optionalProperties=OWNER_CHANNEL` works.
    detail_url = f"https://api.chzzk.naver.com/service/v1/clips/{clip_id}/detail?optionalProperties=OWNER_CHANNEL"
    detail_resp = requests.get(detail_url, headers=headers, timeout=20)
    detail_resp.raise_for_status()
    detail = detail_resp.json().get("content") or {}
    (clip_dir / "detail.json").write_text(json.dumps(detail, ensure_ascii=False, indent=2), encoding="utf-8")

    play_url = f"https://api.chzzk.naver.com/service/v1/play-info/clip/{clip_id}"
    play_resp = requests.get(play_url, headers=headers, timeout=20)
    play_resp.raise_for_status()
    play_info = play_resp.json().get("content") or {}
    (clip_dir / "meta.json").write_text(json.dumps(play_info, ensure_ascii=False, indent=2), encoding="utf-8")

    vid = play_info.get("videoId")
    inkey = play_info.get("inKey")
    if not vid or not inkey:
        raise RuntimeError(f"Missing videoId/inKey for clip {clip_id}: {play_info}")

    pb_url = f"https://apis.naver.com/neonplayer/vodplay/v2/playback/{vid}?key={inkey}"
    pb_resp = requests.get(pb_url, headers={"User-Agent": ua, "Accept": "application/json"}, timeout=20)
    pb_resp.raise_for_status()
    pb = pb_resp.json()
    (clip_dir / "playback.json").write_text(json.dumps(pb, ensure_ascii=False, indent=2), encoding="utf-8")

    best_url = None
    best_h = -1
    best_bw = -1
    for period in pb.get("period", []):
        for aset in period.get("adaptationSet", []):
            for rep in aset.get("representation", []):
                h = int(rep.get("height") or 0)
                bw = int(rep.get("bandwidth") or 0)
                base_list = rep.get("baseURL") or []
                base = base_list[0].get("value") if base_list else None
                if base and (h > best_h or (h == best_h and bw > best_bw)):
                    best_h = h
                    best_bw = bw
                    best_url = base

    if not best_url:
        raise RuntimeError(f"No playable representation URL found for clip {clip_id}")

    title = play_info.get("contentTitle") or detail.get("clipTitle") or ""
    owner = (play_info.get("ownerChannel") or {}).get("channelName") or ""
    raw_mp4 = clip_dir / "raw.mp4"
    print(f"=== {clip_id} | {owner} | {title} | {best_h}p bw={best_bw} ===", flush=True)

    cmd = [ffmpeg_bin, "-y", "-nostdin", "-v", "warning", "-i", best_url, "-c", "copy"]
    if ".m3u8" in best_url or "hls" in best_url.lower():
        cmd += ["-bsf:a", "aac_adtstoasc"]
    cmd += ["-movflags", "+faststart", str(raw_mp4)]
    subprocess.run(cmd, check=True)

    probe = probe_media(ffprobe_bin, raw_mp4)
    (clip_dir / "ffprobe.json").write_text(json.dumps(probe["raw"], ensure_ascii=False, indent=2), encoding="utf-8")

    result = {
        "clip_id": clip_id,
        "title": title,
        "owner_channel": owner,
        "source_url": f"https://chzzk.naver.com/clips/{clip_id}",
        "raw_mp4": str(raw_mp4),
        "duration_sec": probe["duration_sec"],
        "size_bytes": probe["size_bytes"],
        "height": best_h,
    }

    if extract_media:
        wav_path = clip_dir / "audio_16k.wav"
        mp3_path = clip_dir / "listen.mp3"
        sheet_path = clip_dir / "sheet.jpg"

        subprocess.run(
            [
                ffmpeg_bin, "-y", "-nostdin", "-v", "error",
                "-i", str(raw_mp4),
                "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                str(wav_path),
            ],
            check=True,
        )
        subprocess.run(
            [
                ffmpeg_bin, "-y", "-nostdin", "-v", "error",
                "-i", str(raw_mp4),
                "-vn", "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame", "-b:a", "64k",
                str(mp3_path),
            ],
            check=True,
        )
        dur = max(1.0, probe["duration_sec"])
        fps = min(1.0, max(0.08, 12.0 / dur))
        subprocess.run(
            [
                ffmpeg_bin, "-y", "-nostdin", "-v", "error",
                "-i", str(raw_mp4),
                "-vf", f"fps={fps:.4f},scale=360:-1,tile=4x3",
                "-frames:v", "1", "-q:v", "3",
                str(sheet_path),
            ],
            check=False,
        )
        result["audio_16k"] = str(wav_path)
        result["listen_mp3"] = str(mp3_path)
        result["sheet_jpg"] = str(sheet_path)

    print(f"  saved: {raw_mp4} ({probe['duration_sec']:.2f}s, {probe['size_bytes'] / 1048576:.2f} MB)", flush=True)
    return result


def main() -> None:
    ap = argparse.ArgumentParser(description="Download CHZZK clips with metadata and analysis extracts.")
    ap.add_argument("clips", nargs="+", help="CHZZK clip IDs or full URLs")
    ap.add_argument("--out-dir", required=True, help="Output directory (one subdir per clip)")
    ap.add_argument("--config", default=None, help="Path to config.json")
    ap.add_argument("--ffmpeg", default=None, help="Override ffmpeg binary")
    ap.add_argument("--ffprobe", default=None, help="Override ffprobe binary")
    ap.add_argument("--no-extract", action="store_true", help="Skip wav/mp3/contact-sheet extraction")
    args = ap.parse_args()

    cfg = load_config(args.config)
    ffmpeg_bin = resolve_bin(args.ffmpeg, "FFMPEG_BIN", cfg, "ffmpeg", "ffmpeg")
    ffprobe_bin = resolve_bin(args.ffprobe, "FFPROBE_BIN", cfg, "ffprobe", "ffprobe")
    ua = (cfg.get("recording") or {}).get("chzzk_user_agent") or DEFAULT_UA

    out_root = Path(args.out_dir)
    out_root.mkdir(parents=True, exist_ok=True)

    summary = []
    for raw in args.clips:
        cid = extract_clip_id(raw)
        summary.append(fetch_clip(cid, out_root, ffmpeg_bin, ffprobe_bin, ua, extract_media=not args.no_extract))

    (out_root / "fetch_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Done. Fetched {len(summary)} clip(s).")


if __name__ == "__main__":
    main()
