# kr-stream-clip-toolkit

一套经过实战打磨的 **CHZZK / SOOP 直播切片抓取、录制、语音识别、双语字幕压制、封面制作与 B 站投稿** 开源工具链与经验总结。

> An open-source, battle-tested toolkit and operational playbook for fetching, recording, transcribing, subtitling (bilingual ASS), cover-making, and publishing Korean/multilingual livestream clips (CHZZK & SOOP) to Bilibili.

> **说明**：本仓库仅开源通用脚本、配置模板与工作流经验，**不包含**任何原始视频/音频、平台 Cookie、账号信息、本地模型权重或商业字体文件。

---

## 核心能力与架构

```mermaid
flowchart LR
    A["输入源\nCHZZK / SOOP 切片·直播·VOD"] --> B["采集层\nAPI解析 / 多线程HLS录制"]
    B --> C["分析层\n自适应DSP / faster-whisper / 可选Gemini多模态"]
    C --> D["精翻与编排\n术语表 / 说话人区分 / 画面注释"]
    D --> E["渲染与质检\nASS双语字幕 / Pillow封面 / FFmpeg抽帧"]
    E --> F["投稿层\nbiliup (--submit web) / 去重 / 退避重试"]
```

- **CHZZK 短切片**：直连 `play-info` 与 `neonplayer` 回放接口下载最高码率原画，并自动导出 `audio_16k.wav`、`listen.mp3` 和 4×3 预览图。
- **CHZZK / SOOP 直播与 VOD 多线程录制**：绕开单线程 `ffmpeg` 在滑动 HLS 播放列表上丢包的问题，支持分片并发拉取、Token 自动刷新、类别低带宽轮询（如仅在 `음악/노래` 歌回环节开录）。
- **声学 DSP 候选检测 + 断点续跑转写**：基于自适应响度与短时动态识别歌曲区间（避免误杀高混响/镲片导致的高频谱平坦度片段）；`faster-whisper` 禁用上下文串联防止死循环幻觉。
- **可选多模态辅助**：通过 Gemini Interactions API 对短视频进行“看画面 + 听语音 + 读弹幕/打赏框”联合解析，或对数小时演唱会音频按 15 分钟步长 + 1 分钟重叠切片分段。
- **双语字幕 + 封面 + 质检**：内置横屏 `720p`、浅色/白底加粗描边、竖屏 `720×1280` 黑边排布、高清 `1080p` 四套 ASS 样式预设；自动检测本机 `h264_nvenc` 是否真实可用并回退 `libx264`；自动截取验收帧。
- **丢包抢救参考工具**：对偶发丢包的旧 MKV 录播扫描真实包级 PTS 断层，无损抽取完好窗口并加短淡入淡出拼回可播 MP4。
- **稳健 B 站投稿**：封装 `biliup`，默认 `--submit web`、本地/远端双重去重、限流错误码（`21566` / `21540` / `21070`）递增退避、极简简介校验开关，以及可逆隐藏旧稿件（`--only-self`）。

---

## 目录结构

```text
kr-stream-clip-toolkit/
├── config/
│   ├── config.example.json          # 工具路径、编码、Whisper、B站投稿参数模板
│   ├── glossary.example.json        # 主播译名/粉丝名/常用梗术语表模板
│   └── upload_job.example.json      # 投稿清单示例
├── rules/
│   ├── bilibili-clip-desc.example.md # Agent 规则模板：B 站极简简介约束
│   └── storage-layout.example.md     # Agent 规则模板：大文件与缓存远离系统盘
├── templates/
│   ├── clip_job.example.json        # 字幕/封面/渲染任务描述示例
│   └── bilingual_style_presets.md   # 四套实测 ASS 布局预设说明
├── scripts/
│   ├── _common.py                   # 配置/环境/PATH 解析、FFmpeg 转义、编码器实测
│   ├── chzzk_clip_fetch.py          # CHZZK 短切片原画下载与预处理
│   ├── chzzk_vod_download.py        # CHZZK fMP4 HLS VOD 多线程下载
│   ├── chzzk_live_record.py         # CHZZK 直播多线程 fMP4 录制 + 类别监听
│   ├── soop_live_record.py          # SOOP 直播多线程 HLS 录制（含 Cookie 清洗）
│   ├── audio_dsp_scan.py            # 自适应歌回 DSP 扫描 + 直播分段索引监测
│   ├── whisper_transcribe.py        # faster-whisper 分块断点续跑转写
│   ├── gemini_multimodal_analyze.py # 可选 Gemini 多模态解析与演唱会分段
│   ├── subtitle_and_render.py       # 双语 ASS 生成 + Pillow 封面 + FFmpeg 压制
│   ├── salvage_corrupted_mkv.py     # 丢包 MKV 按 PTS 抢救工具
│   └── biliup_upload.py             # biliup 幂等投稿与限流退避封装
└── docs/
    ├── 01-workflow-overview.md      # 三条核心端到端工作流
    ├── 02-platform-notes.md         # CHZZK / SOOP 平台接口与录播细节
    ├── 03-translation-and-ass.md    # 翻译规范、弹幕/TTS 标注、字幕布局与封面
    ├── 04-bilibili-publishing.md    # biliup 实战、风控限流、简介与标题偏好
    ├── 05-lessons-learned.md        # 全量踩坑与解决方案速查表
    └── 06-glossary-and-naming.md    # 术语表维护与译名一致性原则
```

---

## 快速开始

### 1. 环境与外部工具
- **Python 3.10+**
  ```bash
  pip install -r requirements.txt
  ```
  如需本地 GPU 识别或 Gemini 多模态辅助，按 `requirements.txt` 注释取消对应可选依赖。
- **外部 CLI**（自行安装，不要提交二进制文件）：
  - `ffmpeg` & `ffprobe`（需包含 `libass` 支持）
  - `yt-dlp`（用于 SOOP 直播/VOD 及 CHZZK VOD 签名解析）
  - `deno`（可选，供 `yt-dlp` extractor 运行 JS 挑战）
  - `biliup`（[biliup-rs](https://github.com/biliup/biliup-rs)，推荐 `v1.5.0+`）

### 2. 配置本地参数
```bash
cp config/config.example.json config/config.json
cp config/glossary.example.json config/glossary.json
```
所有敏感文件（`config/config.json`、`config/glossary.json`、`cookies.json`、音视频、字幕产物）均已写入 `.gitignore`。
脚本按 **CLI 参数 → 环境变量 → `config/config.json` → 系统 `PATH`** 顺序解析路径。

### 3. 典型短切片流程示例
```bash
# 1) 拉取 CHZZK 切片与预览素材
python scripts/chzzk_clip_fetch.py --out-dir ./workspace/clips https://chzzk.naver.com/clips/<CLIP_ID>

# 2) 本地 Whisper 转写（可选加 --glossary config/glossary.json）
python scripts/whisper_transcribe.py \
  --wav ./workspace/clips/<CLIP_ID>/audio_16k.wav \
  --out-dir ./workspace/clips/<CLIP_ID> \
  --language ko --word-timestamps

# 3) 按 templates/clip_job.example.json 填写精翻台词与封面文案，生成 ASS、封面并压制 + 抽帧验收
python scripts/subtitle_and_render.py --job ./workspace/my_job.json --manifest-out ./workspace/render_manifest.json

# 4) 人工目视确认抽帧与封面后，dry-run 校验再投稿 B 站
python scripts/biliup_upload.py --manifest ./workspace/render_manifest.json --strict-minimal-desc --dry-run
python scripts/biliup_upload.py --manifest ./workspace/render_manifest.json --strict-minimal-desc
```

---

## 文档导航
- [01-workflow-overview.md](docs/01-workflow-overview.md) — 短切片翻译 / 直播歌回与舞蹈切片 / 长回放与演唱会分段三条流水线
- [02-platform-notes.md](docs/02-platform-notes.md) — CHZZK 与 SOOP API、HLS/fMP4、Cookie 清洗与直播 vs 回放策略
- [03-translation-and-ass.md](docs/03-translation-and-ass.md) — 口语化译法、TTS/弹幕区分、白底与竖屏布局、封面制作
- [04-bilibili-publishing.md](docs/04-bilibili-publishing.md) — `--submit web`、去重、限流退避、极简简介规范与可逆替换
- [05-lessons-learned.md](docs/05-lessons-learned.md) — 实战踩坑与修复矩阵（强烈推荐先读）
- [06-glossary-and-naming.md](docs/06-glossary-and-naming.md) — 成员译名、粉丝名保留原则与梗词本土化

---

## 合规与版权声明
- 请尊重原作者与直播平台条款，在取得许可或符合二创规范的前提下剪辑转载，并清晰标注原始链接与出处。
- 本仓库采用 **MIT License**（见 [LICENSE](LICENSE)）。
