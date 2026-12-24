"""Resilient CHZZK live recorder.

Modes:
  --mode mt      (recommended) Concurrent fMP4 HLS segment downloader to eliminate
                 single-threaded ffmpeg packet drops on sliding live playlists.
  --mode ffmpeg  Fallback single-stream remux into Matroska (.mkv).

Optional:
  --watch-category "음악/노래"  Low-bandwidth polling; records only while the stream
                              is in the target category (e.g., singing segments).
Stop cleanly at any time by creating `<out_dir>/tmp/STOP_RECORDING`.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urljoin

import requests
from requests.adapters import HTTPAdapter

from _common import DEFAULT_UA, load_config, log_line, now_strs, probe_media, resolve_bin


def fetch_live_detail(channel_id: str, ua: str) -> dict:
    url = f"https://api.chzzk.naver.com/service/v2/channels/{channel_id}/live-detail"
    resp = requests.get(url, headers={"User-Agent": ua}, timeout=20)
    resp.raise_for_status()
    return resp.json().get("content") or {}


def pick_best_variant(master_url: str, session: requests.Session) -> tuple[str, dict]:
    resp = session.get(master_url, timeout=15)
    resp.raise_for_status()
    lines = [ln.strip() for ln in resp.text.splitlines() if ln.strip()]
    best_bw = -1
    best_url = master_url
    best_info: dict = {"bandwidth": 0, "resolution": "master", "frame_rate": ""}
    for i, ln in enumerate(lines):
        if ln.startswith("#EXT-X-STREAM-INF:") and i + 1 < len(lines) and not lines[i + 1].startswith("#"):
            m_bw = re.search(r"BANDWIDTH=(\d+)", ln)
            m_res = re.search(r"RESOLUTION=([0-9x]+)", ln)
            m_fps = re.search(r"FRAME-RATE=([0-9.]+)", ln)
            bw = int(m_bw.group(1)) if m_bw else 0
            if bw > best_bw:
                best_bw = bw
                best_url = urljoin(master_url, lines[i + 1])
                best_info = {
                    "bandwidth": bw,
                    "resolution": m_res.group(1) if m_res else "",
                    "frame_rate": m_fps.group(1) if m_fps else "",
                }
    return best_url, best_info


def parse_chunklist(text: str, base_url: str) -> tuple[str | None, list[tuple[int, str]]]:
    m_seq = re.search(r"#EXT-X-MEDIA-SEQUENCE:(\d+)", text)
    seq = int(m_seq.group(1)) if m_seq else 0
    m_map = re.search(r'#EXT-X-MAP:URI="([^"]+)"', text)
    map_url = urljoin(base_url, m_map.group(1)) if m_map else None
    segs: list[tuple[int, str]] = []
    cur = seq
    for ln in text.splitlines():
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        segs.append((cur, urljoin(base_url, s)))
        cur += 1
    return map_url, segs


def save_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def record_mt_session(
    channel_id: str,
    out_dir: Path,
    ffmpeg_bin: str,
    ffprobe_bin: str,
    ua: str,
    session_idx: int,
    max_workers: int,
    watch_category: str | None,
    log_file: Path,
) -> None:
    sess_dir = out_dir / "tmp" / "mt_raw" / f"sess_{session_idx:02d}"
    seg_dir = sess_dir / "segs"
    seg_dir.mkdir(parents=True, exist_ok=True)
    stop_flag = out_dir / "tmp" / "STOP_RECORDING"

    http = requests.Session()
    http.headers.update({"User-Agent": ua})
    adapter = HTTPAdapter(pool_connections=max_workers * 2, pool_maxsize=max_workers * 2, max_retries=2)
    http.mount("https://", adapter)

    detail = fetch_live_detail(channel_id, ua)
    pb_raw = detail.get("livePlaybackJson")
    if not pb_raw:
        log_line("No livePlaybackJson available yet.", log_file)
        return
    pb = json.loads(pb_raw) if isinstance(pb_raw, str) else pb_raw
    hls = next((m for m in pb.get("media", []) if m.get("mediaId") == "HLS" or m.get("protocol") == "HLS"), None)
    if not hls or not hls.get("path"):
        log_line("No HLS media path in livePlaybackJson.", log_file)
        return

    var_url, vinfo = pick_best_variant(hls["path"], http)
    log_line(f"MT recorder started sess_{session_idx:02d} ({vinfo})", log_file)

    got_seqs: set[int] = set()
    missing_seqs: list[int] = []
    init_saved = False
    last_seq = -1
    last_api_check = time.time()

    def dl_seg(item: tuple[int, str]) -> tuple[int, bool]:
        sq, url = item
        out = seg_dir / f"seg_{sq:08d}.m4v"
        if out.exists() and out.stat().st_size > 0:
            return sq, True
        for attempt in range(3):
            try:
                r = http.get(url, timeout=10)
                if r.status_code == 200 and r.content:
                    out.write_bytes(r.content)
                    return sq, True
            except Exception:
                time.sleep(0.3 * (attempt + 1))
        return sq, False

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
        while not stop_flag.exists():
            try:
                pl = http.get(var_url, timeout=10)
                if pl.status_code in (401, 403, 404, 410):
                    detail = fetch_live_detail(channel_id, ua)
                    if detail.get("status") != "OPEN":
                        log_line("Stream closed during token refresh.", log_file)
                        break
                    pb = json.loads(detail["livePlaybackJson"]) if isinstance(detail["livePlaybackJson"], str) else detail["livePlaybackJson"]
                    hls = next(m for m in pb["media"] if m.get("mediaId") == "HLS" or m.get("protocol") == "HLS")
                    var_url, _ = pick_best_variant(hls["path"], http)
                    continue
                pl.raise_for_status()
                map_url, segs = parse_chunklist(pl.text, var_url)
                if map_url and not init_saved:
                    ir = http.get(map_url, timeout=10)
                    if ir.status_code == 200 and ir.content:
                        (sess_dir / "init.mp4").write_bytes(ir.content)
                        init_saved = True

                if segs:
                    first_sq = segs[0][0]
                    if last_seq >= 0 and first_sq > last_seq + 1:
                        gap = list(range(last_seq + 1, first_sq))
                        missing_seqs.extend(gap)
                        log_line(f"WARNING missed {len(gap)} seg(s): {gap[0]}..{gap[-1]}", log_file)
                    todo = [(sq, u) for (sq, u) in segs if sq not in got_seqs]
                    if todo:
                        futs = [ex.submit(dl_seg, it) for it in todo]
                        for f in concurrent.futures.as_completed(futs):
                            sq, ok = f.result()
                            if ok:
                                got_seqs.add(sq)
                                last_seq = max(last_seq, sq)
            except Exception as exc:
                log_line(f"Playlist fetch error: {exc}", log_file)

            if time.time() - last_api_check >= 30:
                last_api_check = time.time()
                try:
                    d = fetch_live_detail(channel_id, ua)
                    if d.get("status") == "CLOSE":
                        log_line("Stream status=CLOSE; finalizing session.", log_file)
                        break
                    cat = d.get("liveCategoryValue") or ""
                    if watch_category and cat and cat != watch_category:
                        log_line(f"Category left '{watch_category}' -> '{cat}'; stopping session.", log_file)
                        break
                except Exception as exc:
                    log_line(f"API poll error: {exc}", log_file)
            time.sleep(1.2)

    sorted_segs = sorted(seg_dir.glob("seg_*.m4v"))
    out_mp4 = out_dir / "tmp" / "mt_raw" / f"sess_{session_idx:02d}.mp4"
    init_path = sess_dir / "init.mp4"
    if init_path.exists() and sorted_segs:
        raw_cat = sess_dir / "joined.fmp4"
        with raw_cat.open("wb") as wf:
            wf.write(init_path.read_bytes())
            for sp in sorted_segs:
                wf.write(sp.read_bytes())
        subprocess.run(
            [ffmpeg_bin, "-hide_banner", "-loglevel", "warning", "-y", "-i", str(raw_cat), "-c", "copy", "-movflags", "+faststart", str(out_mp4)],
            check=False,
        )
        raw_cat.unlink(missing_ok=True)
    probe = probe_media(ffprobe_bin, out_mp4) if out_mp4.exists() else {}
    meta = {
        "session_idx": session_idx,
        "segments_saved": len(sorted_segs),
        "missing_seqs": missing_seqs,
        "output_mp4": str(out_mp4),
        "duration_sec": probe.get("duration_sec", 0.0),
        "size_bytes": probe.get("size_bytes", 0),
        "ended": now_strs(),
    }
    save_json(sess_dir / "meta.json", meta)
    log_line(f"Session {session_idx:02d} finalized: {len(sorted_segs)} segs, {len(missing_seqs)} missing -> {out_mp4.name}", log_file)


def record_ffmpeg_loop(channel_id: str, out_dir: Path, ffmpeg_bin: str, ffprobe_bin: str, ua: str, log_file: Path) -> None:
    raw_dir = out_dir / "tmp" / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    meta_path = out_dir / "recording_meta.json"
    stop_flag = out_dir / "tmp" / "STOP_RECORDING"

    meta = {
        "channel_id": channel_id,
        "live_url": f"https://chzzk.naver.com/live/{channel_id}",
        "recorder_started": now_strs(),
        "recorder_ended": None,
        "final_status": "RECORDING",
        "parts": [],
    }
    save_json(meta_path, meta)

    existing = sorted(raw_dir.glob("live_part_*.mkv"))
    nums = [int(m.group(1)) for p in existing if (m := re.search(r"live_part_(\d+)\.mkv$", p.name))]
    part_idx = (max(nums) + 1) if nums else 1
    fails = 0
    http = requests.Session()
    http.headers.update({"User-Agent": ua})

    while not stop_flag.exists():
        try:
            detail = fetch_live_detail(channel_id, ua)
        except Exception as exc:
            fails += 1
            log_line(f"API error ({fails}): {exc}", log_file)
            if fails >= 8:
                meta["final_status"] = "API_ERROR"
                break
            time.sleep(min(30, 5 * fails))
            continue

        if detail.get("status") == "CLOSE":
            log_line("status=CLOSE; waiting 30s to confirm...", log_file)
            time.sleep(30)
            detail2 = fetch_live_detail(channel_id, ua)
            if detail2.get("status") == "OPEN" and detail2.get("livePlaybackJson"):
                continue
            meta["final_status"] = "CLOSE"
            break

        pb_raw = detail.get("livePlaybackJson")
        if not pb_raw:
            time.sleep(10)
            continue
        pb = json.loads(pb_raw) if isinstance(pb_raw, str) else pb_raw
        hls = next((m for m in pb.get("media", []) if m.get("mediaId") == "HLS" or m.get("protocol") == "HLS"), None)
        if not hls or not hls.get("path"):
            time.sleep(10)
            continue
        var_url, vinfo = pick_best_variant(hls["path"], http)
        part_path = raw_dir / f"live_part_{part_idx:03d}.mkv"
        err_log = raw_dir / f"live_part_{part_idx:03d}.ffmpeg.log"
        cmd = [
            ffmpeg_bin, "-hide_banner", "-loglevel", "warning", "-y",
            "-user_agent", ua, "-rw_timeout", "20000000",
            "-i", var_url, "-c", "copy", "-f", "matroska", str(part_path),
        ]
        log_line(f"Recording part {part_idx:03d} ({vinfo}) -> {part_path.name}", log_file)
        t0 = time.time()
        with err_log.open("a", encoding="utf-8") as ef:
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=ef)
            while proc.poll() is None:
                if stop_flag.exists():
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    break
                time.sleep(2)
        elapsed = time.time() - t0
        probe = probe_media(ffprobe_bin, part_path)
        meta["parts"].append(
            {
                "part_idx": part_idx,
                "file": str(part_path),
                "exit_code": proc.returncode,
                "elapsed_sec": round(elapsed, 1),
                "size_bytes": probe.get("size_bytes", 0),
                "duration_sec": probe.get("duration_sec", 0.0),
            }
        )
        save_json(meta_path, meta)
        if elapsed < 10.0 and probe.get("size_bytes", 0) < 100_000:
            fails += 1
            if fails >= 5:
                meta["final_status"] = "FFMPEG_FAIL"
                break
            time.sleep(min(30, 5 * fails))
        else:
            fails = 0
            part_idx += 1
            time.sleep(5)

    meta["recorder_ended"] = now_strs()
    if meta["final_status"] == "RECORDING":
        meta["final_status"] = "STOPPED_BY_FLAG"
    save_json(meta_path, meta)


def main() -> None:
    ap = argparse.ArgumentParser(description="Resilient CHZZK live recorder.")
    ap.add_argument("--channel-id", required=True, help="CHZZK 32-char channel ID")
    ap.add_argument("--out-dir", required=True, help="Project output directory")
    ap.add_argument("--mode", choices=["mt", "ffmpeg"], default="mt", help="mt (concurrent fMP4, recommended) or ffmpeg (MKV)")
    ap.add_argument("--watch-category", default=None, help="Optional category filter (e.g. '음악/노래')")
    ap.add_argument("--workers", type=int, default=6, help="Concurrent HTTP workers in mt mode")
    ap.add_argument("--config", default=None, help="Path to config.json")
    args = ap.parse_args()

    cfg = load_config(args.config)
    ffmpeg_bin = resolve_bin(None, "FFMPEG_BIN", cfg, "ffmpeg", "ffmpeg")
    ffprobe_bin = resolve_bin(None, "FFPROBE_BIN", cfg, "ffprobe", "ffprobe")
    ua = (cfg.get("recording") or {}).get("chzzk_user_agent") or DEFAULT_UA

    out_dir = Path(args.out_dir)
    (out_dir / "tmp").mkdir(parents=True, exist_ok=True)
    log_file = out_dir / "tmp" / "record_chzzk.log"
    stop_flag = out_dir / "tmp" / "STOP_RECORDING"

    if args.mode == "ffmpeg":
        record_ffmpeg_loop(args.channel_id, out_dir, ffmpeg_bin, ffprobe_bin, ua, log_file)
        return

    sess_idx = 1
    if args.watch_category:
        log_line(f"Watching {args.channel_id} for category='{args.watch_category}' (poll=30s)", log_file)
        while not stop_flag.exists():
            try:
                d = fetch_live_detail(args.channel_id, ua)
                if d.get("status") == "CLOSE":
                    log_line("Stream status=CLOSE. Exiting watcher.", log_file)
                    break
                if (d.get("liveCategoryValue") or "") == args.watch_category:
                    record_mt_session(args.channel_id, out_dir, ffmpeg_bin, ffprobe_bin, ua, sess_idx, args.workers, args.watch_category, log_file)
                    sess_idx += 1
            except Exception as exc:
                log_line(f"Poll error: {exc}", log_file)
            time.sleep(30)
    else:
        record_mt_session(args.channel_id, out_dir, ffmpeg_bin, ffprobe_bin, ua, sess_idx, args.workers, None, log_file)


if __name__ == "__main__":
    main()
