"""Shared helpers for kr-stream-clip-toolkit.

Configuration precedence (highest to lowest):
  1. Explicit CLI arguments
  2. Environment variables (e.g. CLIP_CONFIG, FFMPEG_BIN, BILIUP_COOKIES, ...)
  3. config/config.json (or path passed via --config / CLIP_CONFIG)
  4. Built-in defaults / PATH lookup via shutil.which()
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "config.json"
EXAMPLE_CONFIG_PATH = REPO_ROOT / "config" / "config.example.json"

CST = timezone(timedelta(hours=8))
KST = timezone(timedelta(hours=9))

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    cfg: dict[str, Any] = {}
    if EXAMPLE_CONFIG_PATH.exists():
        cfg = json.loads(EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8"))

    target = config_path or os.environ.get("CLIP_CONFIG") or DEFAULT_CONFIG_PATH
    p = Path(target)
    if p.exists():
        user_cfg = json.loads(p.read_text(encoding="utf-8"))
        cfg = _deep_merge(cfg, user_cfg)
    elif config_path:
        raise FileNotFoundError(f"Config file not found: {p}")
    return cfg


def resolve_bin(
    cli_val: str | None,
    env_key: str,
    cfg: dict[str, Any],
    cfg_key: str,
    fallback_name: str,
) -> str:
    candidate = cli_val or os.environ.get(env_key) or (cfg.get("paths") or {}).get(cfg_key) or fallback_name
    found = shutil.which(candidate)
    if found:
        return found
    p = Path(candidate)
    if p.exists():
        return str(p)
    return candidate


def resolve_path(
    cli_val: str | None,
    env_key: str,
    cfg: dict[str, Any],
    cfg_key: str,
    default_val: str = "",
) -> str:
    return str(cli_val or os.environ.get(env_key) or (cfg.get("paths") or {}).get(cfg_key) or default_val)


def setup_temp_env(tmp_dir: Path) -> None:
    """Redirect TEMP/TMP into project tmp_dir so large intermediates stay off C:."""
    tmp_dir.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = str(tmp_dir)
    os.environ["TMP"] = str(tmp_dir)


def setup_cuda_dlls(nvidia_site_packages: str | Path | None = None) -> list[str]:
    """Add pip-installed NVIDIA runtime DLL directories (cublas/cudnn) to PATH on Windows."""
    if not nvidia_site_packages:
        return []
    base = Path(nvidia_site_packages)
    if not base.exists():
        return []
    added: list[str] = []
    for sub in sorted(base.iterdir()):
        bin_dir = sub / "bin"
        if bin_dir.is_dir():
            s = str(bin_dir)
            added.append(s)
            add_fn = getattr(os, "add_dll_directory", None)
            if add_fn is not None:
                try:
                    add_fn(s)
                except OSError:
                    pass
    if added:
        os.environ["PATH"] = os.pathsep.join(added) + os.pathsep + os.environ.get("PATH", "")
    return added


def now_strs() -> dict[str, str]:
    now_utc = datetime.now(timezone.utc)
    return {
        "utc": now_utc.strftime("%Y-%m-%d %H:%M:%S"),
        "kst": now_utc.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S"),
        "cst": now_utc.astimezone(CST).strftime("%Y-%m-%d %H:%M:%S"),
    }


def fmt_hms(sec: float) -> str:
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return f"{h:02d}:{m:02d}:{s:05.2f}"


def fmt_mmss(sec: float) -> str:
    total = max(0, int(round(sec)))
    return f"{total // 60:02d}:{total % 60:02d}"


def ass_time(sec: float) -> str:
    cs_total = max(0, int(round(max(0.0, sec) * 100)))
    h = cs_total // 360000
    m = (cs_total % 360000) // 6000
    s = (cs_total % 6000) // 100
    cs = cs_total % 100
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def escape_ffmpeg_filter_path(path: str | Path) -> str:
    """Escape Windows backslashes and drive-letter colon for ffmpeg ass/subtitles filter."""
    s = str(path).replace("\\", "/")
    s = s.replace(":", r"\:")
    s = s.replace("'", r"\'")
    return s


def log_line(msg: str, log_file: Path | None = None) -> None:
    ts = datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        with log_file.open("a", encoding="utf-8") as f:
            f.write(line + "\n")


def probe_media(ffprobe_bin: str, path: Path, timeout: int = 30) -> dict[str, Any]:
    if not path.exists() or path.stat().st_size == 0:
        return {"exists": False, "size_bytes": 0, "duration_sec": 0.0, "streams": []}
    out = subprocess.check_output(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-show_entries",
            "format=duration,size,bit_rate:stream=codec_type,codec_name,width,height,r_frame_rate,nb_frames,sample_rate,channels",
            "-of",
            "json",
            str(path),
        ],
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    info = json.loads(out)
    dur = float((info.get("format") or {}).get("duration") or 0.0)
    return {
        "exists": True,
        "size_bytes": path.stat().st_size,
        "duration_sec": round(dur, 3),
        "streams": info.get("streams") or [],
        "raw": info,
    }


def detect_working_encoder(ffmpeg_bin: str, preferred: str = "auto") -> str:
    """Test whether h264_nvenc actually encodes on the current driver; fall back to libx264."""
    if preferred == "libx264":
        return "libx264"
    if preferred not in ("auto", "h264_nvenc"):
        return preferred
    # Note: merely checking `-encoders` is insufficient when driver NVENC API < ffmpeg requirement.
    test = subprocess.run(
        [
            ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=256x256:d=0.1",
            "-frames:v",
            "1",
            "-c:v",
            "h264_nvenc",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    return "h264_nvenc" if test.returncode == 0 else "libx264"


def parse_cookies_string(raw_cookies: str) -> dict[str, str]:
    """Strip Set-Cookie metadata attributes and return plain name->value pairs."""
    ignored = {"domain", "path", "expires", "max-age", "secure", "httponly", "samesite"}
    pairs: dict[str, str] = {}
    for chunk in raw_cookies.split(";"):
        part = chunk.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        key = k.strip()
        if key.lower() in ignored:
            continue
        pairs[key] = v.strip()
    return pairs
