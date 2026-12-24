# 06. 术语表维护与译名一致性原则

保持长期切片频道的译名统一，能显著降低观众搜索成本，也能提高 Whisper 专有名词识别率。

## 1. 三条核心命名原则
1. **已确认官方/社区通用中文名 → 严格统一**
   - 在 `config/glossary.json` 中记录每位成员的韩文名、中文全称、简称、所属期数、平台 ID。
   - 标题、标签、字幕正文尽量使用同一套译法，不要一条写音译、下一条写意译。
2. **未确认有通用中文名的粉丝名 → 保留原名，不要自造音译**
   - 强行音译小众粉丝名很容易造成圈内观众困惑或显得不专业。
   - 若官方有英文/罗马字写法可保持英文；否则直接保留韩文原词。
3. **普通梗词 / 游戏术语 → 按中文语境自然意译**
   - 例：游戏搬砖/打金梗 `쌀먹` → “恰米”；平台打赏货币 `치즈` → “芝士”（必要时括注韩元/人民币换算）。

## 2. 联动 Whisper `initial_prompt`
在 `config/glossary.json` 的 `whisper_initial_prompt_terms` 中填入团体名、成员韩文名与常见歌曲/专辑英文名。运行 `whisper_transcribe.py --glossary config/glossary.json` 时，这些词会自动注入 `initial_prompt`，显著改善冷门人名与专有名词转写准确率。

## 3. 多人协同与 Agent 规则
- 可以把精简简介规范（`rules/bilibili-clip-desc.example.md`）和大盘存储规范（`rules/storage-layout.example.md`）放到你的 AI 编程/自动化工具全局规则目录中，避免每次重复叮嘱。
- 实际 `config/glossary.json` 可按个人关注圈层维护；建议公开分享时只提供脱敏示例，或单独维护公共 Wiki 术语表。
