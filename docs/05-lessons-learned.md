# 05. 实战踩坑与解决方案速查表

每一条都来自真实生产环境中的翻车与修复。

| 分类 | 踩坑现象 | 根因 | 实测解决方案 |
| :--- | :--- | :--- | :--- |
| **CHZZK API** | `/service/v1/clips/{id}` 返回 404；带部分 `optionalProperties` 返回 400 | 接口路径与查询参数变更 | 改用 `/service/v1/clips/{id}/detail?optionalProperties=OWNER_CHANNEL` + `/service/v1/play-info/clip/{id}` + `neonplayer/vodplay/v2/playback` |
| **CHZZK VOD** | 下载后的 MP4 只有几秒黑屏或卡死 | VOD manifest 含多个 `#EXT-X-MAP` 段（如片头/占位段） | 按 `#EXT-X-MAP` 切分 section，挑选累计 `#EXTINF` 时长最长的 main section 再合并 |
| **直播录流** | `ffmpeg -i <m3u8>` 录下来的视频间歇性掉帧/跳时间 | 单线程顺序拉片遇到抖动，滑动播放列表滚过导致永久丢片 | 改用多线程并发分片下载器（`chzzk_live_record.py --mode mt`、`soop_live_record.py`）并记录 `missing_seqs` |
| **SOOP 鉴权** | 直接把 `yt-dlp` 返回的 `cookies` 传给 HTTP 请求或 ffmpeg 失败 | `cookies` 字符串含 `Domain/Path/Expires/SameSite` 等 Set-Cookie 属性 | 用 `parse_cookies_string()` 剔除属性键，只保留纯 `k=v` |
| **丢包抢救** | 对丢包 MKV 直接 `-ss ... -to ...` 裁剪严重音画错位/杂音 | 损坏时间戳导致 seek 漂移与断口爆音 | 用 `salvage_corrupted_mkv.py` 扫描真实视频包 PTS 连续段，先 `-copyts -avoid_negative_ts disabled` 切本地窗口，再逐段 `trim/atrim` + 短淡入淡出拼接 |
| **编码器** | `ffmpeg -encoders` 明明列出 `h264_nvenc`，运行时却报错退出 | 显卡驱动 NVENC API 版本低于新版 ffmpeg 要求（例如 13.0 < 13.1） | **不要只查 `-encoders` 列表**；用 `lavfi` 渲染 1 帧空黑画面做真实探测（见 `_common.py:detect_working_encoder`），失败自动回退 `libx264` |
| **Windows FFmpeg** | `-vf ass=D:\path\sub.ass` 报错找不到滤镜或路径解析失败 | 反斜杠与盘符冒号 `:` 被滤镜图语法误解析 | 统一转为正斜杠并转义盘符冒号与单引号（`ass='D\:/path/sub.ass'`），或切换 `cwd` 用相对文件名 |
| **ASS 乱码** | 烧录出的中文字幕变乱码或部分符号消失 | 无 BOM 的 UTF-8 在部分 Windows `libass` 下误判编码 | 写 `.ass` 时统一使用 `encoding="utf-8-sig"` |
| **验收图豆腐块** | 校验拼图上的中文角标全部变成 `□□□` | 使用了不含中文的 `arialbd.ttf` 等英文字体 | Pillow 绘制中文时一律显式指定中文字体（`Noto Sans SC` / `ZCOOLKuaiLe` / `LXGWWenKai` / `Microsoft YaHei`） |
| **白底字幕隐身** | 画板/网页/白底界面上的双语字幕发虚看不清 | 默认描边太细、浅色韩文字与白底撞色 | 使用 `white_bg=True` 模式加粗深色描边（`ZH` ≥ 3.8、`KO` ≥ 2.8）并偏暖调字色 |
| **竖屏画面被挡** | 竖屏 Shorts 切片字幕盖住主体或与平台 Logo 打架 | 沿用横屏 Bottom-Center 布局 | 先抽帧量出上下黑边 `y` 坐标，把中文标题放上黑边、双语字幕放 Logo 下方黑底区 |
| **DSP 歌回漏检** | 响亮的摇滚/混响副歌被 DSP 判定为噪声丢掉 | 错加了 `spec_flat > 0.32` 过滤阈值 | CHZZK 现场混响与镲片频谱平坦度常在 `0.45–0.58`，**不要用高 `spec_flat` 一刀切** |
| **Whisper 幻觉循环** | 转写出几十行重复的“감사합니다 / 시청해주셔서 감사합니다” | 开启了 `condition_on_previous_text=True` 或长音频无断点 | 务必设置 `condition_on_previous_text=False`、`compression_ratio_threshold=2.2`、`temperature=(0.0, 0.2, 0.4)`；歌回设 `vad_filter=False` 防吞前奏；每 3 分钟 JSONL 落盘 |
| **Whisper CUDA** | Windows 下 `faster-whisper` 报找不到 `cublas64_*.dll` / `cudnn*.dll` | pip 安装的 NVIDIA runtime DLL 未在 `PATH` / DLL 搜索目录 | 启动模型前遍历 `site-packages/nvidia/*/bin` 调用 `os.add_dll_directory()` 并注入 `PATH` |
| **B 站投稿** | 连续上传报 `21566` / `21540` / `21070` 或超时后重复稿件 | 触发投稿频率风控 / 未做远端标题查重 | 默认 `--submit web`，间隔 ≥25s，遇限流码做递增退避，上传前查 `biliup list` 双重去重 |
| **系统盘爆满** | 跑完一场直播/歌回后 `C:` 空间见底 | 临时音频、模型、venv、中间帧落在 `%TEMP%` 或用户目录 | 把项目、`_tools`、`_fonts`、`_models` 与 `TEMP`/`TMP` 全部分流到大容量数据盘（见 `rules/storage-layout.example.md`） |
| **手写/画面重绘** | 替换静态信纸/图文时雪花粒子被盖住、背景发糊 | 静态修补块覆盖动态前景，简单闭运算丢失高频纸纹 | 若做高阶原图文字替换，需结合时序中值干净底板、高频纹理回贴、前景亮色粒子差分叠加与每帧亚像素运动追踪 |
