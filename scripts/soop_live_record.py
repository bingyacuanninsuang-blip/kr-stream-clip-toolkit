"""Multi-threaded SOOP HLS live recorder (recommended over single-threaded ffmpeg).

Key design points learned in production:
  - yt-dlp returns Set-Cookie strings containing Domain/Path/Expires attributes;
    strip those attributes before sending them as HTTP Cookie headers.
  - Refresh signed HLS tokens proactively (every 30 min) and on 401/403/404/410.
  - Download TS chunks concurrently so sliding playlists do not drop segments.
  - Flush contiguous chunks into batched `mt_XXXX.ts` files and append CSV rows
    (`filename,start_sec,end_sec`) so downstream watchers can index live.
  - Stop cleanly by creating `<out_dir>/tmp/STOP_RECORDING`.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import urljoin

import requests
from requests.adapters import HTTPAdapter

from _common import DEFAULT_UA, load_config, log_line, now_strs, parse_cookies_string, resolve_bin


def fetch_soop_info(ytdlp_bin: str, url: str) -> dict:
    proc = subprocess.run(
        [ytdlp_bin, "--dump-json", "--no-download", url],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=45,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"yt-dlp exit {proc.returncode}: {err[-500:]}")
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    return json.loads(lines[-1])


def pick_best_format(info: dict) -> dict:
    fmts = info.get("formats") or []
    orig = [f for f in fmts if f.get("format_id") == "hls-original"]
    if orig:
        return orig[0]
    if fmts:
        return sorted(fmts, key=lambda f: (f.get("height") or 0, f.get("tbr") or 0), reverse=True)[0]
    return info


def apply_headers_and_cookies(session: requests.Session, fmt: dict, info: dict, page_url: str, fallback_ua: str) -> None:
    hdrs = fmt.get("http_headers") or info.get("http_headers") or {}
    session.headers.clear()
    session.headers.update(
        {
            "User-Agent": hdrs.get("User-Agent") or fallback_ua,
            "Referer": hdrs.get("Referer") or page_url,
            "Accept": "*/*",
        }
    )
    session.cookies.clear()
    raw_cookies = fmt.get("cookies") or info.get("cookies") or ""
    if raw_cookies:
        for k, v in parse_cookies_string(raw_cookies).items():
            session.cookies.set(k, v, domain=".sooplive.com")


def parse_m3u8(text: str, base_url: str) -> list[tuple[int, str, float]]:
    m_seq = re.search(r"#EXT-X-MEDIA-SEQUENCE:(\d+)", text)
    seq = int(m_seq.group(1)) if m_seq else 0
    segs: list[tuple[int, str, float]] = []
    cur = seq
    dur = 4.0
    for ln in text.splitlines():
        s = ln.strip()
        if not s:
            continue
        if s.startswith("#EXTINF:"):
            try:
                dur = float(s.split(":", 1)[1].split(",", 1)[0])
            except ValueError:
                pass
            continue
        if s.startswith("#"):
            continue
        segs.append((cur, urljoin(base_url, s), dur))
        cur += 1
    return segs


def save_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def flush_batch(
    batch_items: list[tuple[int, Path, float]],
    batch_idx: int,
    raw_dir: Path,
    csv_path: Path,
    cum_t: float,
    log_file: Path,
) -> float:
    if not batch_items:
        return cum_t
    out_name = f"mt_{batch_idx:04d}.ts"
    out_path = raw_dir / out_name
    tmp_path = raw_dir / (out_name + ".tmp")
    total_dur = 0.0
    total_bytes = 0
    with tmp_path.open("wb") as wf:
        for _, p, d in batch_items:
            data = p.read_bytes()
            wf.write(data)
            total_bytes += len(data)
            total_dur += d
    tmp_path.replace(out_path)
    end_t = cum_t + total_dur
    with csv_path.open("a", encoding="utf-8") as cf:
        cf.write(f"{out_name},{cum_t:.3f},{end_t:.3f}\n")
    log_line(
        f"Flushed {out_name}: seq={batch_items[0][0]}..{batch_items[-1][0]} "
        f"({len(batch_items)} chunks, ~{total_dur:.1f}s, {total_bytes / 1048576:.1f} MB)",
        log_file,
    )
    for _, p, _ in batch_items:
        p.unlink(missing_ok=True)
    return end_t


def main() -> None:
    ap = argparse.ArgumentParser(description="Multi-threaded SOOP HLS live recorder.")
    ap.add_argument("--url", required=True, help="SOOP live URL, e.g. https://play.sooplive.com/<id>/<bno>")
    ap.add_argument("--out-dir", required=True, help="Project output directory")
    ap.add_argument("--chunks-per-file", type=int, default=30, help="Number of TS chunks per flushed mt_XXXX.ts")
    ap.add_argument("--workers", type=int, default=6, help="Concurrent HTTP download workers")
    ap.add_argument("--config", default=None, help="Path to config.json")
    args = ap.parse_args()

    cfg = load_config(args.config)
    ytdlp_bin = resolve_bin(None, "YTDLP_BIN", cfg, "yt_dlp", "yt-dlp")
    fallback_ua = (cfg.get("recording") or {}).get("soop_user_agent") or DEFAULT_UA

    out_dir = Path(args.out_dir)
    raw_dir = out_dir / "tmp" / "raw"
    seg_dir = out_dir / "tmp" / "mt_segs"
    raw_dir.mkdir(parents=True, exist_ok=True)
    seg_dir.mkdir(parents=True, exist_ok=True)
    log_file = out_dir / "tmp" / "record_soop.log"
    meta_path = out_dir / "recording_meta_mt.json"
    csv_path = raw_dir / "part_mt.csv"
    stop_flag = out_dir / "tmp" / "STOP_RECORDING"

    meta: dict = {
        "live_url": args.url,
        "id": "",
        "uploader": "",
        "uploader_id": "",
        "title": "",
        "format_id": "",
        "resolution": "",
        "started": now_strs(),
        "ended": None,
        "final_status": "RECORDING",
        "chunks_saved": 0,
        "missing_seqs": [],
        "batches_flushed": 0,
    }
    save_json(meta_path, meta)

    session = requests.Session()
    adapter = HTTPAdapter(pool_connections=args.workers * 2, pool_maxsize=args.workers * 2, max_retries=2)
    session.mount("https://", adapter)
    session.mount("http://", adapter)

    hls_url: str | None = None
    got_seqs: dict[int, tuple[int, Path, float]] = {}
    flushed_seqs: set[int] = set()
    missing_set: set[int] = set()
    existing_mt = sorted(raw_dir.glob("mt_*.ts"))
    nums = [int(m.group(1)) for p in existing_mt if (m := re.match(r"mt_(\d+)\.ts$", p.name))]
    batch_idx = (max(nums) + 1) if nums else 1
    cum_t = 0.0
    last_seen_max = -1
    offline_checks = 0
    last_refresh = 0.0

    def refresh_stream() -> bool | None:
        nonlocal hls_url, offline_checks, last_refresh
        try:
            info = fetch_soop_info(ytdlp_bin, args.url)
        except Exception as exc:
            msg = str(exc)
            if any(k in msg.lower() for k in ("not live", "offline", "no longer live", "ended")):
                offline_checks += 1
                log_line(f"Offline check {offline_checks}/3: {msg}", log_file)
                return False
            log_line(f"Token refresh error: {msg}", log_file)
            return None
        if not info.get("is_live", False):
            offline_checks += 1
            log_line(f"is_live=False ({offline_checks}/3)", log_file)
            return False
        offline_checks = 0
        fmt = pick_best_format(info)
        hls_url = fmt.get("url")
        apply_headers_and_cookies(session, fmt, info, args.url, fallback_ua)
        last_refresh = time.time()
        meta["id"] = str(info.get("id") or "")
        meta["uploader"] = str(info.get("uploader") or "")
        meta["uploader_id"] = str(info.get("uploader_id") or "")
        meta["title"] = str(info.get("fulltitle") or info.get("title") or "")
        meta["format_id"] = str(fmt.get("format_id") or "")
        meta["resolution"] = f"{fmt.get('width')}x{fmt.get('height')}"
        save_json(meta_path, meta)
        log_line(f"Refreshed token: {meta['format_id']} {meta['resolution']} uploader={meta['uploader_id']}", log_file)
        return True

    def dl_chunk(item: tuple[int, str, float]) -> tuple[int, Path, float, bool]:
        sq, seg_url, dur = item
        out_p = seg_dir / f"seg_{sq:08d}.ts"
        if out_p.exists() and out_p.stat().st_size > 10_000:
            return sq, out_p, dur, True
        for attempt in range(5):
            try:
                r = session.get(seg_url, timeout=10)
                if r.status_code == 200 and len(r.content) > 10_000:
                    out_p.write_bytes(r.content)
                    return sq, out_p, dur, True
                if r.status_code in (401, 403):
                    return sq, out_p, dur, False
            except Exception:
                pass
            time.sleep(0.25 * (attempt + 1))
        return sq, out_p, dur, False

    log_line(f"Starting SOOP MT recorder for {args.url}", log_file)
    if refresh_stream() is False and offline_checks >= 3:
        meta["final_status"] = "OFFLINE"
        meta["ended"] = now_strs()
        save_json(meta_path, meta)
        return

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        pl_errs = 0
        while not stop_flag.exists():
            if not hls_url or (time.time() - last_refresh) > 1800:
                res = refresh_stream()
                if res is False and offline_checks >= 3:
                    meta["final_status"] = "OFFLINE"
                    break
                if not hls_url:
                    time.sleep(5)
                    continue

            try:
                r = session.get(hls_url, timeout=8)
                if r.status_code in (401, 403, 404, 410):
                    log_line(f"Playlist HTTP {r.status_code}; refreshing token...", log_file)
                    res = refresh_stream()
                    if res is False and offline_checks >= 3:
                        meta["final_status"] = "OFFLINE"
                        break
                    time.sleep(1.0)
                    continue
                r.raise_for_status()
                pl_errs = 0
                segs = parse_m3u8(r.text, hls_url)
                if segs:
                    first_sq = segs[0][0]
                    if last_seen_max >= 0 and first_sq > last_seen_max + 1:
                        for msq in range(last_seen_max + 1, first_sq):
                            if msq not in got_seqs and msq not in missing_set:
                                missing_set.add(msq)
                                meta["missing_seqs"].append(msq)
                                log_line(f"WARNING missed seq {msq}", log_file)
                    todo = [it for it in segs if it[0] not in got_seqs and it[0] not in flushed_seqs]
                    if todo:
                        futs = [ex.submit(dl_chunk, it) for it in todo]
                        for fut in concurrent.futures.as_completed(futs):
                            sq, out_p, dur, ok = fut.result()
                            if ok:
                                got_seqs[sq] = (sq, out_p, dur)
                                last_seen_max = max(last_seen_max, sq)
                                meta["chunks_saved"] = len(got_seqs) + len(flushed_seqs)
                        ready = sorted(sq for sq in got_seqs if sq not in flushed_seqs)
                        if len(ready) >= args.chunks_per_file:
                            take = ready[: args.chunks_per_file]
                            batch = [got_seqs.pop(sq) for sq in take]
                            flushed_seqs.update(take)
                            cum_t = flush_batch(batch, batch_idx, raw_dir, csv_path, cum_t, log_file)
                            batch_idx += 1
                            meta["batches_flushed"] = batch_idx - 1
                            save_json(meta_path, meta)
            except Exception as exc:
                pl_errs += 1
                log_line(f"Playlist fetch error ({pl_errs}): {exc}", log_file)
                if pl_errs >= 4:
                    res = refresh_stream()
                    pl_errs = 0
                    if res is False and offline_checks >= 3:
                        meta["final_status"] = "OFFLINE"
                        break
            time.sleep(1.1)

    tail = sorted(sq for sq in got_seqs if sq not in flushed_seqs)
    if tail:
        batch = [got_seqs.pop(sq) for sq in tail]
        flushed_seqs.update(tail)
        cum_t = flush_batch(batch, batch_idx, raw_dir, csv_path, cum_t, log_file)
        meta["batches_flushed"] = batch_idx
    if meta["final_status"] == "RECORDING":
        meta["final_status"] = "STOPPED_BY_FLAG"
    meta["ended"] = now_strs()
    save_json(meta_path, meta)
    log_line(
        f"SOOP MT recorder exited: status={meta['final_status']}, chunks={meta['chunks_saved']}, missing={len(meta['missing_seqs'])}",
        log_file,
    )


if __name__ == "__main__":
    main()
