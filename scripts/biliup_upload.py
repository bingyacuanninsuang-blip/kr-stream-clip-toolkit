"""Idempotent biliup CLI uploader for Bilibili clip batches.

Features grounded in production usage:
  - Enforces `--submit web` (configurable via config.json / BILI_SUBMIT).
  - Deduplicates against both local `bili_submissions.json` and remote `biliup list`.
  - Handles rate-limit codes (21566 / 21540 / 21070 / "频繁") with progressive backoff.
  - Optional `--strict-minimal-desc` guard checking that descriptions stay minimal.
  - Safe reversible replacement (`--replace-old-bvid`) sets old video to `--only-self`
    instead of performing an irreversible delete.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
from pathlib import Path

from _common import load_config, resolve_bin, resolve_path


def parse_ids(out: str) -> tuple[str, int]:
    m_bv = re.search(r'"bvid"\s*:\s*(?:String\(")?(BV[0-9A-Za-z]+)', out)
    m_aid = re.search(r'"aid"\s*:\s*(?:Number\()?(\d+)', out)
    return (m_bv.group(1) if m_bv else ""), (int(m_aid.group(1)) if m_aid else 0)


def existing_remote_titles(biliup_bin: str, cookie_path: str) -> dict[str, str]:
    try:
        out = subprocess.check_output(
            [biliup_bin, "-u", cookie_path, "list", "-m", "2"],
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        found: dict[str, str] = {}
        for ln in out.splitlines():
            m = re.match(r"^(BV[0-9A-Za-z]+)\t(.+?)\t", ln)
            if m:
                found[m.group(2).strip()] = m.group(1)
        return found
    except Exception:
        return {}


def check_minimal_desc(desc: str) -> list[str]:
    banned = ["自制中韩双语字幕", "自制双语字幕", "欢迎弹幕", "欢迎指正", "三连", "欢迎支持"]
    return [tok for tok in banned if tok in desc]


def upload_one(
    idx: int,
    item: dict,
    biliup_bin: str,
    cookie_path: str,
    bcfg: dict,
    submit_mode: str,
) -> dict:
    title = item["title"].strip()
    if len(title) > 80:
        raise ValueError(f"Title exceeds 80 chars ({len(title)}): {title}")
    tags = ",".join(item.get("tags") or []) if isinstance(item.get("tags"), list) else str(item.get("tags") or "")

    cmd = [
        biliup_bin, "-u", cookie_path, "upload",
        "--submit", submit_mode,
        "--copyright", str(item.get("copyright", bcfg.get("copyright", 2))),
        "--source", item["source"],
        "--tid", str(item.get("tid", bcfg.get("tid", 27))),
        "--title", title,
        "--desc", item["desc"],
        "--tag", tags,
        "--limit", str(bcfg.get("upload_limit", 3)),
        "--yes",
    ]
    if item.get("cover"):
        cmd += ["--cover", item["cover"]]
    cmd.append(item["file"])

    max_attempts = int(bcfg.get("max_retries", 3))
    base_backoff = int(bcfg.get("rate_limit_backoff_seconds", 90))
    bvid, aid, dt = "", 0, 0.0

    for attempt in range(1, max_attempts + 1):
        t0 = time.time()
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        dt = time.time() - t0
        out = proc.stdout
        print(f"--- UPLOAD [{idx}] {item['id']} attempt {attempt}/{max_attempts} exit={proc.returncode} {dt:.1f}s ---", flush=True)
        for ln in out.splitlines()[-15:]:
            print("  ", ln, flush=True)
        bvid, aid = parse_ids(out)
        if proc.returncode == 0 and bvid:
            break
        if proc.returncode == 0 and not bvid:
            rm = existing_remote_titles(biliup_bin, cookie_path)
            if title in rm:
                bvid = rm[title]
                break
        if attempt == max_attempts:
            raise RuntimeError(f"Upload failed for {item['id']}: exit={proc.returncode}, bvid={bvid}")
        if any(code in out for code in ("21566", "21540", "21070", "频繁")):
            wait = base_backoff * attempt
            print(f"Rate limit detected; sleeping {wait}s...", flush=True)
            time.sleep(wait)
        else:
            time.sleep(20 * attempt)

    return {
        "index": idx,
        "id": item["id"],
        "title": title,
        "tags": item.get("tags"),
        "source": item["source"],
        "bvid": bvid,
        "aid": aid,
        "url": f"https://www.bilibili.com/video/{bvid}",
        "file": item["file"],
        "size_bytes": item.get("size", 0),
        "elapsed_sec": round(dt, 1),
    }


def hide_old_video(biliup_bin: str, cookie_path: str, old_bvid: str) -> None:
    proc = subprocess.run(
        [biliup_bin, "-u", cookie_path, "video", "visibility", old_bvid, "--only-self", "--yes"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    print(f"Set old video {old_bvid} to only-self (exit={proc.returncode}): {proc.stdout.strip()[:300]}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description="Upload rendered clips to Bilibili via biliup CLI.")
    ap.add_argument("--manifest", required=True, help="render_manifest.json or upload job JSON array")
    ap.add_argument("--out", default=None, help="Submissions record JSON (default: bili_submissions.json next to manifest)")
    ap.add_argument("--cookies", default=None, help="Override biliup cookies.json path")
    ap.add_argument("--submit", default=None, help="Override biliup --submit mode (default: web)")
    ap.add_argument("--strict-minimal-desc", action="store_true", help="Fail if descriptions contain CTA/subtitle boilerplate")
    ap.add_argument("--replace-old-bvid", default=None, help="When uploading a single-item fix, hide old BV via --only-self")
    ap.add_argument("--config", default=None, help="Path to config.json")
    ap.add_argument("--dry-run", action="store_true", help="Validate manifest and print commands without uploading")
    args = ap.parse_args()

    cfg = load_config(args.config)
    bcfg = cfg.get("bilibili") or {}
    biliup_bin = resolve_bin(None, "BILIUP_BIN", cfg, "biliup", "biliup")
    cookie_path = resolve_path(args.cookies, "BILIUP_COOKIES", cfg, "biliup_cookies", "./cookies.json")
    submit_mode = args.submit or os.environ.get("BILI_SUBMIT") or bcfg.get("submit_mode", "web")
    interval = int(bcfg.get("interval_seconds", 25))

    manifest_path = Path(args.manifest)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    out_json = Path(args.out) if args.out else manifest_path.with_name("bili_submissions.json")

    if args.strict_minimal_desc:
        for item in manifest:
            hits = check_minimal_desc(item.get("desc", ""))
            if hits:
                raise ValueError(f"Description for {item['id']} violates minimal-desc rule (found: {hits})")

    if args.dry_run:
        print(f"DRY RUN: {len(manifest)} item(s) | biliup={biliup_bin} | submit={submit_mode} | cookies={cookie_path}")
        for i, item in enumerate(manifest, 1):
            print(f"  [{i}] {item['id']} | title={item['title']} ({len(item['title'])} chars) | file={item['file']}")
        return

    if not Path(cookie_path).exists():
        raise FileNotFoundError(f"biliup cookies file not found: {cookie_path}")

    done = json.loads(out_json.read_text(encoding="utf-8")) if out_json.exists() else []
    done_ids = {d["id"] for d in done if d.get("bvid")}
    remote = existing_remote_titles(biliup_bin, cookie_path)

    for i, item in enumerate(manifest, 1):
        if item["id"] in done_ids:
            print(f"SKIP local record exists: {item['id']}", flush=True)
            continue
        if item["title"] in remote:
            print(f"SKIP remote title exists: {item['id']} -> {remote[item['title']]}", flush=True)
            done.append({"index": i, "id": item["id"], "title": item["title"], "bvid": remote[item["title"]], "url": f"https://www.bilibili.com/video/{remote[item['title']]}"})
            out_json.write_text(json.dumps(done, ensure_ascii=False, indent=2), encoding="utf-8")
            continue
        rec = upload_one(i, item, biliup_bin, cookie_path, bcfg, submit_mode)
        if args.replace_old_bvid and len(manifest) == 1:
            hide_old_video(biliup_bin, cookie_path, args.replace_old_bvid)
            rec["replaced_bvid"] = args.replace_old_bvid
        done.append(rec)
        out_json.write_text(json.dumps(done, ensure_ascii=False, indent=2), encoding="utf-8")
        if i < len(manifest):
            time.sleep(interval)

    print(f"Done. Total recorded submissions: {len(done)} -> {out_json}", flush=True)


if __name__ == "__main__":
    main()
