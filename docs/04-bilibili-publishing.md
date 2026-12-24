# 04. B 站投稿与运营经验（biliup）

## 1. 推荐工具与提交模式
- 工具：[biliup-rs](https://github.com/biliup/biliup-rs)（建议 `v1.5.0+`）。
- **使用 `--submit web`**：在实操中显式指定网页提交接口最稳定；可通过环境变量 `BILI_SUBMIT` 或 `config.json` 覆盖。
- **常见参数**：
  - 转载切片：`--copyright 2 --source <原切片链接>`
  - 分区示例：`--tid 27`（综合；音乐/舞蹈等可按稿件类型调整）
  - 并发分片：`--limit 3`（跨境或代理环境下适中并发最稳）
  - 标题长度：硬限制 **≤ 80 字符**，上传前做断言检查。

## 2. 标题与简介风格偏好
> 对应可复用规则模板：[rules/bilibili-clip-desc.example.md](../rules/bilibili-clip-desc.example.md)

- **标题**：简短、自然、符合 B 站互联网语境，不要每条都套用冗长的 `【中韩双语】【XXX】...` 公式化前缀，抓最直观的笑点/槽点即可。
- **简介（极简原则）**：
  - **只保留原切片链接和原标题（加主播韩/中文名）**：
    ```text
    原切片：https://chzzk.naver.com/clips/<clip_id>
    原标题：<clipTitle>（<channelName> / <中文名>）
    ```
  - **不要写剧情/内容总结**（看视频就知道了）。
  - **不要加模板化套话**（如“自制中韩双语字幕”、“有听岔的地方欢迎弹幕评论指正”、“欢迎支持/三连”等）。
  - 如需自动把关，可在调用 `biliup_upload.py` 时加上 `--strict-minimal-desc`。

## 3. 幂等去重、限流与错误码处理
- **本地 + 远端双重去重**：
  - 每次成功立即落盘 `bili_submissions.json`；重跑脚本自动跳过已完成 ID。
  - 上传前拉取 `biliup list -m 2`，若远端已存在同名标题则直接记录 BV 号，避免网络超时导致重复投稿。
- **批量间隔**：连续多条独立投稿之间建议 `sleep 25~50s`。
- **限流 / 频繁错误码**：
  - 遇到 `21566`、`21540`、`21070` 或返回含 `"频繁"` 时，立即做长递增退避（如 90s / 180s / 270s，重度触发时 15m+），切勿死循环高频轰炸。
- **上传后核验**：等待数秒再查 `biliup list`，确认稿件进入 `开放浏览` 或正常审核状态。

## 4. 修正稿件的安全替换策略
- **不要未经确认直接删稿**（删除不可逆且会丢掉评论/弹幕/播放量）。
- 发现字幕/剪辑有明显错误需要重传时，推荐流程：
  1. 先上传修复版并拿到新 BV 号；
  2. 通过 `biliup video visibility <old_bvid> --only-self --yes` 将旧稿件设为“仅自己可见”（完全可逆）；
  3. 在 `bili_submissions.json` 里保留 `replaced_bvid` 溯源记录。
  (`biliup_upload.py --replace-old-bvid <OLD_BV>` 已内置该流程。)

## 5. Cookie 安全
- `cookies.json` 等同于账号登录凭证，**严禁提交进 Git 仓库、贴到公开日志或分享给他人**。
- 本仓库 `.gitignore` 已默认屏蔽 `*cookies*.json` 与 `config/config.json`。
