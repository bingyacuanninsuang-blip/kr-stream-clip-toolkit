# 02. 平台接口与录播技术笔记（CHZZK / SOOP）

> 提示：流媒体平台的私有/半公开 API 可能随时调整，本文记录的是实测稳定方案与排错思路，具体字段请以实时响应为准。

## 1. CHZZK（치지직）

### 短切片（Clips）
- **容易踩坑**：`GET https://api.chzzk.naver.com/service/v1/clips/{clip_id}` 会返回 **404**；`/detail?optionalProperties=COMMENT_COUNT` 在某些参数下会报 400。
- **实测可用端点**：
  1. 详情与频道信息：
     `GET https://api.chzzk.naver.com/service/v1/clips/{clip_id}/detail?optionalProperties=OWNER_CHANNEL`
  2. 播放凭证（拿 `videoId` 与 `inKey`）：
     `GET https://api.chzzk.naver.com/service/v1/play-info/clip/{clip_id}`
  3. 回放流列表（拿最高分辨率 MP4 / HLS）：
     `GET https://apis.naver.com/neonplayer/vodplay/v2/playback/{videoId}?key={inKey}`
- 下载 HLS 时给 `ffmpeg` 加上 `-bsf:a aac_adtstoasc` 和 `-movflags +faststart`。

### 直播（Live）
- 频道直播状态与播放清单：`GET https://api.chzzk.naver.com/service/v2/channels/{channel_id}/live-detail`（或 `v3`）。
- 关注字段：
  - `status`（`OPEN` / `CLOSE`）
  - `liveCategoryValue`（例如歌回类别 `음악/노래`，可用于低带宽轮询触发录制）
  - `livePlaybackJson`（解析为 JSON 后取 `mediaId == "HLS"` 的 `path`）
- **为什么要多线程 fMP4 录流而不是直接挂 `ffmpeg -i <m3u8>`？**
  - 跨境直连滑动 HLS 播放列表时，单线程 `ffmpeg` 一旦某片拉取慢或连接抖动，播放列表滚过去就会永久丢片。
  - `chzzk_live_record.py --mode mt` 用线程池并发拉取 `init.mp4` + `seg_XXXXXXXX.m4v`，并记录 `missing_seqs` 精确告警。
- **判断下播的防抖**：收到 `status=CLOSE` 后至少等待 30 秒二次确认，防止主播短暂切流/断线重连误停录。

### VOD 回放
- 查询频道最新 VOD：`GET https://api.chzzk.naver.com/service/v1/channels/{channel_id}/videos?size=5&sortType=LATEST`
- VOD 详情：`GET https://api.chzzk.naver.com/service/v3/videos/{videoNo}`
- 用 `yt-dlp -g -f <format> <vod_url>` 拿到签名 m3u8 后，**注意拆分 `#EXT-X-MAP:` 段**——CHZZK 长 VOD 开头可能包含短片头/占位段，选择总时长最长的 Section 下载主内容，按批限制内存再 `ffmpeg -c copy -movflags +faststart` 封装。

---

## 2. SOOP（原 AfreecaTV）

- `yt-dlp --dump-json --no-download <live_url>` 可直接提取 `formats` 中的 `hls-original`（常为 1080p60 或 1440p60）。
- **关键坑点：Cookie 字符串清洗**
  - `yt-dlp` 返回的 `cookies` 字符串往往混有 `Domain=...; Path=...; Expires=...; Max-Age=...; Secure; HttpOnly; SameSite=...` 属性。
  - 直接塞进 HTTP `Cookie:` 请求头或 `ffmpeg -headers` 会失败或触发鉴权异常，必须像 `_common.py:parse_cookies_string()` 一样过滤掉这些属性键，仅保留纯 `name=value`。
- **Token 续期与并发拉取**
  - 签名 m3u8 与 CDN Cookie 具有时效性；多线程录制器每 30 分钟主动续期，并在遇到 `401 / 403 / 404 / 410` 或连续播放列表异常时立即刷新。
  - 建议每 30 个分片（约 2 分钟）原子 rename 写入 `mt_XXXX.ts` 并追加 `part_mt.csv`，让下游索引脚本无缝读取已落盘的完整文件。
- **何时等回放**：SOOP 直播播放器通常无实时 DVR 回看进度条；开录前的片段只能等下播生成 VOD 后补切。

---

## 3. 通用磁盘与带宽管理
- 1080p60 直播原画通常约 **3.5–4.5 GB/小时**。
- 始终把原始分段、临时音频、抽帧、模型权重放在大容量数据盘的项目目录 `tmp/` 下，**避免塞爆系统盘或 `%TEMP%`**。
- 合并成片通过校验后及时清理中间 `.ts`/`.m4v`/`.frag.mp4` 临时文件。
