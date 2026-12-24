# 01. 核心工作流总览

在实际高频烤肉（韩语/多语直播切片翻译）中，我们沉淀出三条彼此独立、可自由组合的标准流水线。

## 流水线 A：短切片翻译（CHZZK Clips → B 站）
适合 15 秒–3 分钟的爆笑/名场面/联动反应切片：

1. **拉取原片与辅助素材** (`chzzk_clip_fetch.py`)
   - 保存 `detail.json`、`meta.json`、`playback.json`、`ffprobe.json`。
   - 无损下载最高分辨率 `raw.mp4`。
   - 生成 `audio_16k.wav`（Whisper）、`listen.mp3`（快速听校/多模态）、`sheet.jpg`（4×3 关键帧拼图，一眼看清画面布局、是否有弹幕栏、是否竖屏、是否白底）。
2. **转写与多模态核对**
   - 先跑本地 `whisper_transcribe.py`（`--word-timestamps`）拿到初始时间戳。
   - **不要盲信 Whisper**：笑声重叠、TTS 打赏音、游戏背景音、韩英日混说极易听错或幻觉。配合 `listen.mp3`、关键帧放大裁切（读画板/弹幕/答案条）或 `gemini_multimodal_analyze.py clip` 联合校对。
3. **翻译与打轴**
   - 参考 `config/glossary.json` 锁定译名与粉丝名。
   - 区分主播本人、TTS 打赏、联动成员、画板/弹幕注释；结合 `sheet.jpg` 选择 `landscape_720p` / `landscape_white_bg` / `vertical_720x1280` 预设。
4. **渲染、封面与抽帧验收** (`subtitle_and_render.py`)
   - 同时输出成片 `.mp4`、1280×720 封面 `.jpg` 和多张关键时刻验收帧 `*_t*.jpg`。
   - **上传前务必目视检查验收帧**：无遮脸、无重叠、无豆腐块 `□`、白底可读、无错别字。
5. **投稿与状态核验** (`biliup_upload.py`)
   - 先 `--dry-run` 校对标题长度（≤80）、简介格式与标签。
   - 投稿后通过 `biliup list` 确认状态进入“开放浏览”或正常审核队列。

---

## 流水线 B：直播歌回 / 舞蹈实时切片
适合尚未结束、或可能不留回放的直播：

1. **优先判断是否有回放（VOD）**
   - 如果确认该场会留回放且不急着实时发，**等下播拉 VOD 往往更稳、零丢包、画质更可控**。
   - 无回放或需要实时抓包时，启用多线程 HLS 录制（`chzzk_live_record.py --mode mt` 或 `soop_live_record.py`）。
2. **边录边索引（可选）**
   - SOOP 模式下 `soop_live_record.py` 每积攒 N 个分片（如 30 片 ≈ 2 分钟）原子写入 `mt_XXXX.ts` 并追加 `part_mt.csv`。
   - 后台并行运行 `audio_dsp_scan.py --watch-dir --whisper`，每关闭一段自动检测：竖屏黑边占比（识别 Shorts 舞蹈挑战）、运动强度、DSP 音乐区间与缩略图总览。
3. **精确裁切与双版本导出**
   - 舞蹈/竖屏模式若原生嵌入 `1920×1080` 黑边中，先逐像素测出有效画面坐标（例如 `crop=608:1080:656:0`），按需同时输出 `16:9` 原画和 `9:16` 竖版。
   - 跨 TS 切片拼接时使用 `-filter_complex trim/atrim` + `setpts/asetpts` + 首尾短淡入淡出（0.12s / 0.18s），统一 `cfr 60fps`、`aac 48kHz 192k`、`+faststart`。
4. **验证解码完整性**
   - 导出后执行 `ffmpeg -v error -i out.mp4 -f null -` 确保零解码报错，并抽取首/中/尾拼接检查图。
5. **若不幸使用旧单线程录流发生丢包**
   - 使用 `salvage_corrupted_mkv.py` 扫描连续 PTS 区间抢救可播片段。

---

## 流水线 C：长回放 / 线上演唱会全流程
适合 2–11 小时的长回放、歌回或多人线上演唱会：

1. **多线程拉取 VOD** (`chzzk_vod_download.py`)
   - 解析 `#EXT-X-MAP` 选主段落，限制每批并发量控内存。
2. **粗定位（双信号交叉）**
   - **声学 DSP** (`audio_dsp_scan.py`)：快速标出所有持续高能量音乐段。
   - **多模态音频分段** (`gemini_multimodal_analyze.py segment`)：15 分钟步长 + 1 分钟重叠切片，准确分离串烧歌曲、MC 谈话、VCR、开场等待 BGM。
   - 若有回放弹幕或频道内已有粉丝切片，可进一步交叉核对边界。
3. **分离谈话与歌曲**
   - 谈话部分用 `whisper_transcribe.py` 分块 JSONL 断点续跑（每 3 分钟落盘）。
   - 歌曲部分单独高精度打轴，多语种歌曲分别配置对应语种样式（韩 `Malgun Gothic` / 日 `Yu Gothic` / 英 `Arial`）。
4. **三阶段并行导出与投稿**
   - 将“下载分片 → CPU `libx264` 压制+智能选封面 → 限速单列/控并发上传”拆开并行，兼顾吞吐与防风控。
   - 合集（分 P）与独立单稿按需求选择；大批量独立投稿建议间隔 ≥25–50 秒。
