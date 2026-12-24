"""Multi-threaded CHZZK fMP4 HLS VOD downloader.

Uses yt-dlp only to resolve the signed variant m3u8 URL, then downloads segments
concurrently in bounded-RAM batches, selects the main #EXT-X-MAP section, and
remuxes cleanly to a faststart MP4.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

from _common import DEFAULT_UA, load_config, probe_media, resolve_bin


def fetch_bytes(url: str, ua: str, retries: int = 10, timeout: int = 30) -> bytes:
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": ua, "Referer": "https://chzzk.naver.com/"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(min(8.0, 0.5 * (1.7 ** attempt)))
    raise RuntimeError(f"Failed after {retries} retries: {url} | {last_err}")


def resolve_m3u8(ytdlp_bin: str, vod_url: str, fmt: str) -> str:
    cmd = [ytdlp_bin, "-g", "-f", fmt, vod_url]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    if not lines:
        raise RuntimeError(f"yt-dlp returned empty URL for {vod_url} (format={fmt})")
    return lines[-1]


def parse_sections(m3u8_url: str, m3u8_text: str) -> list[dict]:
    """Split HLS VOD manifest by #EXT-X-MAP (CHZZK VODs may prepend short intro/ad sections)."""
    sections: list[dict] = []
    cur_map: str | None = None
    cur_segs: list[str] = []
    cur_dur = 0.0
    pending_dur = 0.0

    for raw in m3u8_text.splitlines():
        ln = raw.strip()
        if not ln:
            continue
        if ln.startswith("#EXT-X-MAP:"):
            q1 = ln.find('URI="')
            if q1 != -1:
                q2 = ln.find('"', q1 + 5)
                uri = ln[q1 + 5 : q2]
                if cur_map is not None or cur_segs:
                    sections.append({"map": cur_map, "segs": cur_segs, "dur": cur_dur})
                cur_map = urllib.parse.urljoin(m3u8_url, uri)
                cur_segs = []
                cur_dur = 0.0
        elif ln.startswith("#EXTINF:"):
            try:
                pending_dur = float(ln[8:].split(",", 1)[0])
            except ValueError:
                pending_dur = 0.0
        elif not ln.startswith("#"):
            cur_segs.append(urllib.parse.urljoin(m3u8_url, ln))
            cur_dur += pending_dur
            pending_dur = 0.0

    if cur_map is not None or cur_segs:
        sections.append({"map": cur_map, "segs": cur_segs, "dur": cur_dur})
    return sections


def main() -> None:
    ap = argparse.ArgumentParser(description="Multi-threaded CHZZK fMP4 HLS VOD downloader.")
    ap.add_argument("--url", required=True, help="CHZZK VOD URL, e.g. https://chzzk.naver.com/video/123456")
    ap.add_argument("--out", required=True, help="Final output MP4 path")
    ap.add_argument("--format", default="best[protocol*=m3u8]/best", help="yt-dlp format selector (e.g. hls-6336)")
    ap.add_argument("--workers", type=int, default=12, help="Concurrent HTTP download threads")
    ap.add_argument("--batch-size", type=int, default=60, help="Segments per RAM flush batch")
    ap.add_argument("--keep-frag", action="store_true", help="Keep raw joined fMP4 file after remux")
    ap.add_argument("--config", default=None, help="Path to config.json")
    args = ap.parse_args()

    cfg = load_config(args.config)
    ytdlp_bin = resolve_bin(None, "YTDLP_BIN", cfg, "yt_dlp", "yt-dlp")
    ffmpeg_bin = resolve_bin(None, "FFMPEG_BIN", cfg, "ffmpeg", "ffmpeg")
    ffprobe_bin = resolve_bin(None, "FFPROBE_BIN", cfg, "ffprobe", "ffprobe")
    ua = (cfg.get("recording") or {}).get("chzzk_user_agent") or DEFAULT_UA

    out_mp4 = Path(args.out)
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    raw_frag = out_mp4.with_suffix(".frag.mp4")

    print(f"Resolving signed m3u8 via {ytdlp_bin} ({args.format})...", flush=True)
    m3u8_url = resolve_m3u8(ytdlp_bin, args.url, args.format)
    m3u8_text = fetch_bytes(m3u8_url, ua).decode("utf-8")
    sections = parse_sections(m3u8_url, m3u8_text)
    if not sections:
        raise RuntimeError("No HLS sections parsed from manifest.")

    for i, sec in enumerate(sections):
        print(f"  Section {i}: segs={len(sec['segs'])}, dur={sec['dur']:.1f}s", flush=True)

    main_idx = max(range(len(sections)), key=lambda i: sections[i]["dur"])
    sec = sections[main_idx]
    segs = sec["segs"]
    total = len(segs)
    print(f"Downloading main section #{main_idx} ({total} segs, {sec['dur']/3600:.2f}h) -> {raw_frag}", flush=True)

    t0 = time.time()
    last_log = t0
    total_bytes = 0
    done = 0

    with raw_frag.open("wb") as fout:
        if sec["map"]:
            init_data = fetch_bytes(sec["map"], ua)
            fout.write(init_data)
            total_bytes += len(init_data)

        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
            for start in range(0, total, args.batch_size):
                batch_urls = segs[start : start + args.batch_size]
                futures = [ex.submit(fetch_bytes, u, ua) for u in batch_urls]
                for fut in futures:
                    chunk = fut.result()
                    fout.write(chunk)
                    total_bytes += len(chunk)
                    done += 1

                now = time.time()
                if now - last_log >= 20.0 or done == total:
                    elapsed = max(0.01, now - t0)
                    mb = total_bytes / 1048576
                    speed = mb / elapsed
                    pct = done / max(1, total) * 100.0
                    eta_m = ((elapsed / done * (total - done)) / 60.0) if done else 0.0
                    print(f"  [{done:5d}/{total}] {pct:5.1f}% | {mb:7.1f} MB | {speed:5.2f} MB/s | ETA {eta_m:.1f}m", flush=True)
                    last_log = now

    print(f"Remuxing -> {out_mp4}", flush=True)
    subprocess.run(
        [ffmpeg_bin, "-hide_banner", "-loglevel", "warning", "-y", "-i", str(raw_frag), "-c", "copy", "-movflags", "+faststart", str(out_mp4)],
        check=True,
    )
    if not args.keep_frag:
        raw_frag.unlink(missing_ok=True)

    probe = probe_media(ffprobe_bin, out_mp4)
    print(json.dumps({"duration_sec": probe["duration_sec"], "size_mb": round(probe["size_bytes"] / 1048576, 2), "streams": probe["streams"]}, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
