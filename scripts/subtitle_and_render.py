"""Config-driven bilingual ASS builder, Pillow cover maker, FFmpeg burner, and QA extractor.

Usage:
  python scripts/subtitle_and_render.py --job templates/clip_job.example.json
  python scripts/subtitle_and_render.py --job my_batch.json --manifest-out ./workspace/render_manifest.json

Accepts either a single job object JSON or a JSON array of job objects.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from _common import (
    ass_time,
    detect_working_encoder,
    escape_ffmpeg_filter_path,
    load_config,
    probe_media,
    resolve_bin,
    resolve_path,
)


def make_ass_header(title: str, preset: str, white_bg: bool = False) -> str:
    if preset == "vertical_720x1280":
        return f"""[Script Info]
Title: {title}
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709
PlayResX: 720
PlayResY: 1280

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: TITLE_ZH,Microsoft YaHei,30,&H00C8FFE0,&H0000FFFF,&H00121218,&H80000000,-1,0,0,0,100,100,1.0,0,1,2.0,0.0,8,20,20,308,1
Style: ZH,Microsoft YaHei,38,&H00FFFFFF,&H0000FFFF,&H00150E1E,&H80000000,-1,0,0,0,100,100,0.6,0,1,3.2,0.8,8,26,26,1066,1
Style: ZH_TTS,Microsoft YaHei,34,&H0080ECFF,&H0000FFFF,&H00150E1E,&H80000000,-1,0,0,0,100,100,0.5,0,1,2.8,0.8,8,26,26,1068,1
Style: ZH_BIG,Microsoft YaHei,42,&H006CE6FF,&H0000FFFF,&H001A0C20,&H80000000,-1,0,0,0,100,100,0.8,0,1,3.6,1.0,8,20,20,1064,1
Style: KO,Malgun Gothic,24,&H00C8EEFF,&H0000FFFF,&H00150E1E,&H80000000,-1,0,0,0,100,100,0.2,0,1,2.2,0.6,8,24,24,1116,1
Style: NOTE,Microsoft YaHei,22,&H009CE6B8,&H0000FFFF,&H00101014,&H80000000,0,0,0,0,100,100,0.4,0,1,1.6,0.0,8,20,20,1158,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    if preset == "landscape_1080p":
        return f"""[Script Info]
Title: {title}
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709
PlayResX: 1920
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: ZH,Noto Sans SC Bold,46,&H00FFFFFF,&H0000FFFF,&H00181220,&H90000000,-1,0,0,0,100,100,0.8,0,1,3.3,1.4,2,70,70,36,1
Style: ZH_BIG,Noto Sans SC Bold,54,&H007CEBFF,&H0000FFFF,&H00261116,&H90000000,-1,0,0,0,100,100,0.9,0,1,3.8,1.5,2,70,70,36,1
Style: ZH_TTS,Noto Sans SC Bold,42,&H0098F0FF,&H0000FFFF,&H00181220,&H90000000,-1,0,0,0,100,100,0.6,0,1,3.1,1.2,2,70,70,36,1
Style: KO,Malgun Gothic,32,&H00D4F2FF,&H0000FFFF,&H00181220,&H90000000,-1,0,0,0,100,100,0.3,0,1,2.6,1.1,2,70,70,104,1
Style: NOTE,Noto Sans SC Bold,26,&H00FFE6AA,&H0000FFFF,&H00201018,&HA0000000,-1,0,0,0,100,100,0.5,0,1,2.6,1.1,7,48,48,40,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    # Default: landscape_720p (auto-thicker outlines when white_bg=True)
    out_zh = 3.8 if white_bg else 3.3
    out_ko = 2.8 if white_bg else 2.3
    ko_col = "&H00FFE6C8" if white_bg else "&H00DDF4FF"
    return f"""[Script Info]
Title: {title}
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: ZH,Microsoft YaHei,37,&H00FFFFFF,&H0000FFFF,&H001F1412,&H90000000,-1,0,0,0,100,100,0.7,0,1,{out_zh},1.1,2,90,60,54,1
Style: ZH_BIG,Microsoft YaHei,43,&H007CEBFF,&H0000FFFF,&H00261116,&H90000000,-1,0,0,0,100,100,0.8,0,1,{out_zh + 0.4},1.3,2,70,50,52,1
Style: ZH_TTS,Microsoft YaHei,34,&H0098F0FF,&H0000FFFF,&H001F1412,&H90000000,-1,0,0,0,100,100,0.5,0,1,{out_zh - 0.2},1.1,2,90,60,54,1
Style: KO,Malgun Gothic,24,{ko_col},&H0000FFFF,&H001F1412,&H90000000,-1,0,0,0,100,100,0.2,0,1,{out_ko},0.9,2,90,60,18,1
Style: NOTE,Microsoft YaHei,21,&H00CBE8FF,&H0000FFFF,&H00201412,&H90000000,-1,0,0,0,100,100,0.3,0,1,2.4,0.8,7,205,30,22,1
Style: DONO,Microsoft YaHei,21,&H00A8F0FF,&H0000FFFF,&H00181024,&H90000000,-1,0,0,0,100,100,0.3,0,1,2.2,0.7,9,40,34,312,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def write_ass(job: dict) -> Path:
    ass_path = Path(job["output_ass"])
    ass_path.parent.mkdir(parents=True, exist_ok=True)
    preset = job.get("preset", "landscape_720p")
    white_bg = bool(job.get("white_bg", False))
    lines: list[str] = []

    if job.get("note"):
        end_t = ass_time(float(job.get("note_end_sec", 6.0)))
        lines.append(rf"Dialogue: 1,0:00:00.20,{end_t},NOTE,,0,0,0,,{{\fad(250,450)}}{job['note']}")

    for ev in job.get("extra_events") or []:
        lines.append(
            f"Dialogue: 1,{ass_time(float(ev['start']))},{ass_time(float(ev['end']))},{ev.get('style', 'NOTE')},,0,0,0,,{ev['text']}"
        )

    for sub in job.get("subtitles") or []:
        s = ass_time(float(sub["start"]))
        e = ass_time(float(sub["end"]))
        st = sub.get("style", "ZH")
        if sub.get("zh"):
            lines.append(f"Dialogue: 3,{s},{e},{st},,0,0,0,,{sub['zh']}")
        if sub.get("ko"):
            lines.append(f"Dialogue: 2,{s},{e},KO,,0,0,0,,{sub['ko']}")

    # UTF-8 with BOM prevents encoding mis-detection under Windows libass builds.
    ass_path.write_text(make_ass_header(job.get("title", job["id"]), preset, white_bg) + "\n".join(lines) + "\n", encoding="utf-8-sig")
    return ass_path


def load_cover_font(font_path: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [font_path, "C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/msyh.ttc"]
    for p in candidates:
        if p and Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def build_cover(job: dict, ffmpeg_bin: str, cover_font: str, verify_dir: Path) -> Path | None:
    cov = job.get("cover")
    if not cov:
        return None
    out_jpg = Path(job["output_cover"])
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    src_jpg = verify_dir / f"{out_jpg.stem}_src.jpg"

    subprocess.run(
        [
            ffmpeg_bin, "-y", "-v", "error",
            "-ss", str(cov.get("timestamp", 1.0)),
            "-i", str(job["raw_video"]),
            "-frames:v", "1", "-q:v", "1",
            str(src_jpg),
        ],
        check=True,
    )
    img = Image.open(src_jpg).convert("RGB")

    # Optional: extract active 16:9/4:3 band from a vertical 720x1280 frame with blurred backdrop.
    vb = cov.get("vertical_band")
    if vb and len(vb) == 4:
        band = img.crop(tuple(vb))
        bg = band.resize((1280, 720), Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(28))
        bg = Image.eval(bg, lambda v: int(v * 0.52))
        fg_h = 720
        fg_w = int(round(band.width * (fg_h / max(1, band.height))))
        fg = band.resize((fg_w, fg_h), Image.Resampling.LANCZOS)
        bg.paste(fg, ((1280 - fg_w) // 2, 0))
        img = bg

    draw = ImageDraw.Draw(img)
    cx = int(cov.get("center_x", img.width // 2))
    stroke_rgb = tuple(cov.get("stroke_rgb", [44, 18, 22]))

    if cov.get("top_text"):
        f_top = load_cover_font(cover_font, int(cov.get("top_size", 64)))
        b1 = draw.textbbox((0, 0), cov["top_text"], font=f_top)
        draw.text(
            (cx - (b1[2] - b1[0]) // 2, int(cov.get("top_y", 468))),
            cov["top_text"],
            font=f_top,
            fill=(255, 255, 255),
            stroke_width=10,
            stroke_fill=stroke_rgb,
        )
    if cov.get("big_text"):
        f_big = load_cover_font(cover_font, int(cov.get("big_size", 100)))
        b2 = draw.textbbox((0, 0), cov["big_text"], font=f_big)
        draw.text(
            (cx - (b2[2] - b2[0]) // 2, int(cov.get("big_y", 546))),
            cov["big_text"],
            font=f_big,
            fill=(255, 234, 88),
            stroke_width=13,
            stroke_fill=stroke_rgb,
        )
    img.save(out_jpg, quality=94)
    return out_jpg


def render_one(job: dict, cfg: dict, ffmpeg_bin: str, ffprobe_bin: str, encoder: str, cover_font: str, verify_dir: Path) -> dict:
    ass_path = write_ass(job)
    cover_path = build_cover(job, ffmpeg_bin, cover_font, verify_dir)
    out_mp4 = Path(job["output_video"])
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    vcfg = cfg.get("video") or {}

    ass_escaped = escape_ffmpeg_filter_path(ass_path)
    cmd = [ffmpeg_bin, "-y", "-v", "error", "-stats", "-i", str(job["raw_video"]), "-vf", f"ass='{ass_escaped}'"]

    if encoder == "h264_nvenc":
        cmd += ["-c:v", "h264_nvenc", "-preset", "p5", "-cq", str(vcfg.get("x264_crf", 19)), "-pix_fmt", "yuv420p"]
    else:
        cmd += ["-c:v", "libx264", "-crf", str(vcfg.get("x264_crf", 19)), "-preset", str(vcfg.get("x264_preset", "medium")), "-pix_fmt", "yuv420p"]

    if vcfg.get("audio_codec", "copy") == "copy":
        cmd += ["-c:a", "copy"]
    else:
        cmd += ["-c:a", str(vcfg["audio_codec"]), "-b:a", str(vcfg.get("audio_bitrate", "192k"))]

    cmd += ["-movflags", "+faststart", str(out_mp4)]
    print(f"Rendering {out_mp4.name} using {encoder}...", flush=True)
    subprocess.run(cmd, check=True)

    samples = []
    for t in job.get("sample_timestamps") or []:
        sp = verify_dir / f"{out_mp4.stem}_t{t}.jpg"
        subprocess.run([ffmpeg_bin, "-y", "-v", "error", "-ss", str(t), "-i", str(out_mp4), "-frames:v", "1", "-q:v", "2", str(sp)], check=True)
        samples.append(str(sp))

    probe = probe_media(ffprobe_bin, out_mp4)
    # Minimal description default: only source URL and original title/channel.
    desc = job.get("desc")
    if not desc and job.get("source_url"):
        orig = job.get("original_title", "")
        ch = job.get("channel_name", "")
        ch_zh = job.get("channel_name_zh", "")
        ch_label = f"{ch} / {ch_zh}" if (ch and ch_zh) else (ch or ch_zh)
        desc = f"原切片：{job['source_url']}\n原标题：{orig}" + (f"（{ch_label}）" if ch_label else "")

    return {
        "id": job["id"],
        "file": str(out_mp4),
        "cover": str(cover_path) if cover_path else "",
        "ass": str(ass_path),
        "size": out_mp4.stat().st_size,
        "title": job["title"],
        "tags": job.get("tags") or [],
        "desc": desc or "",
        "source": job.get("source_url", ""),
        "samples": samples,
        "ffprobe": probe["streams"],
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Build bilingual ASS subtitles, covers, and burn clips via FFmpeg.")
    ap.add_argument("--job", required=True, help="JSON file containing a job object or array of job objects")
    ap.add_argument("--manifest-out", default=None, help="Optional output path for render_manifest.json")
    ap.add_argument("--encoder", default=None, choices=["auto", "libx264", "h264_nvenc"], help="Override video encoder")
    ap.add_argument("--config", default=None, help="Path to config.json")
    args = ap.parse_args()

    cfg = load_config(args.config)
    ffmpeg_bin = resolve_bin(None, "FFMPEG_BIN", cfg, "ffmpeg", "ffmpeg")
    ffprobe_bin = resolve_bin(None, "FFPROBE_BIN", cfg, "ffprobe", "ffprobe")
    cover_font = resolve_path(None, "COVER_FONT", cfg, "cover_font")
    encoder = detect_working_encoder(ffmpeg_bin, args.encoder or (cfg.get("video") or {}).get("encoder", "auto"))

    raw_jobs = json.loads(Path(args.job).read_text(encoding="utf-8"))
    jobs = raw_jobs if isinstance(raw_jobs, list) else [raw_jobs]

    manifest = []
    for job in jobs:
        verify_dir = Path(job.get("verify_dir") or Path(job["output_video"]).parent.parent / "tmp" / "verify")
        verify_dir.mkdir(parents=True, exist_ok=True)
        manifest.append(render_one(job, cfg, ffmpeg_bin, ffprobe_bin, encoder, cover_font, verify_dir))

    out_manifest = Path(args.manifest_out) if args.manifest_out else Path(args.job).with_name("render_manifest.json")
    out_manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Done. Rendered {len(manifest)} clip(s) -> {out_manifest}")


if __name__ == "__main__":
    main()
