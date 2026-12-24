# 双语 ASS 字幕样式预设说明

以下是经过实战验证、可直接配合 [subtitle_and_render.py](../scripts/subtitle_and_render.py) 使用的四套 ASS 布局预设。

## 1. `landscape_720p`（1280×720 横屏常规）
适用于 CHZZK 多数横屏切片（720p）：
- **ZH**：底部居中（`Alignment=2`, `MarginV=54`, `Fontsize=37`），白字深描边（`Outline=3.3`）。
- **ZH_BIG**：爆点/吼叫/强调句（`Fontsize=43`，明黄/浅金配色 `&H007CEBFF`）。
- **ZH_TTS**：TTS / 语音打赏区分色（淡青蓝 `&H0098F0FF`）。
- **KO**：韩文原句放在中文正下方（`Fontsize=24`, `MarginV=18`），浅冰蓝区分层级。
- **NOTE**：左上角开场背景注释（`Alignment=7`, `MarginL=205`, `MarginV=22`），淡入淡出 5–6 秒，避开主播图标或平台角标。
- **DONO**：右上角打赏弹窗下方的小字注释（`Alignment=9`），实际 `MarginV` 需结合画面中弹窗位置微调。

## 2. `landscape_white_bg`（1280×720 浅色/白底画面）
适用于画板（Gartic Phone / Paint）、咖啡馆论坛、白色网页浏览等亮底画面：
- **加粗深色描边**：`ZH` 描边由 `3.3` 加至 `3.8`，`ZH_BIG` 加至 `4.2`，`KO` 加至 `2.8`。
- 颜色略微调暖（`KO` 用 `&H00FFE6C8`），避免浅蓝字在白底上发灰看不清。

## 3. `vertical_720x1280`（720×1280 竖屏 Shorts 切片）
CHZZK 竖屏切片通常是“上黑边韩文原标题 + 中间 16:9 画面 + 下黑边平台 Logo 与黑底空白”：
- **充分利用黑边**：不要把字幕压在中间宝贵的直播画面上！
- **TITLE_ZH**：放在上方韩文原标题下方（`Alignment=8`, `MarginV=308`）。
- **ZH / KO / NOTE**：全部排布在下方 Logo 以下的黑底安全区（需先抽取 1 帧确认实际黑边边界 `y` 坐标，再用 `MarginV` 或 `\pos(x,y)` 精准对齐）。
- **常见 Pitfall**：不同主播/版本的竖屏模板黑边高度略有差异，务必先抽帧量坐标后再批量压制。

## 4. `landscape_1080p`（1920×1080 高清演唱会 / 长录播）
适用于 1080p60 演唱会、全长歌回双语字幕：
- **ZH**：`Noto Sans SC Bold`，`Fontsize=46`, `MarginV=36`（或韩文下置、中文上置，注意与 MV 内嵌硬字幕错位避免重叠）。
- **ORIG_KO / ORIG_JA / ORIG_EN**：按语种分别指定 `Malgun Gothic` / `Yu Gothic` / `Arial`，避免回退缺字或豆腐块 `□`。
- **ZH_MV**：当原片底部已自带韩文硬字幕时，将中文字幕单独定义低位置/强描边样式错位叠加。

## 5. UTF-8 BOM 与字体回退建议
- 写入 `.ass` 文件时统一使用 `encoding="utf-8-sig"`（带 UTF-8 BOM），防止部分 Windows libass/ffmpeg 版本误判编码导致乱码。
- 所有用于 QA 拼图或封面的 Pillow 文本绘制必须显式指定支持中文的字体（如 `Noto Sans SC`、`ZCOOLKuaiLe`、`LXGWWenKai` 或 `Microsoft YaHei`），**不要使用 `arialbd.ttf`**（中文会变 `□`）。
