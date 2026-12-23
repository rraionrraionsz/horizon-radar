# Horizon Radar

[中文工程日报](https://rraionrraionsz.github.io/horizon-radar/) · [订阅 RSS](https://rraionrraionsz.github.io/horizon-radar/feed.xml) · [信源核验](SOURCES.md) · [运行记录](https://github.com/rraionrraionsz/horizon-radar/actions/workflows/daily-summary.yml)

每天从 Hacker News、GitHub Releases 和工程博客中筛选有实现细节、可复现步骤或真实取舍的内容。输出简体中文，最多 15 条。各组按分数入选，缺少合格内容时留空。

| 方向 | 每日上限 | 重点 |
| --- | ---: | --- |
| AI × SaaS · `ai-saas` | 4 | 多租户、鉴权、计量计费、独立开发与维护成本 |
| 大型代码工程化 · `code-engineering` | 4 | Spec、Harness、Ticket Tree、SpannerCG、质量门禁 |
| AI 工具 · `ai-tools` | 4 | Claude Code、Codex、Antigravity、Pi、BMad、MCP、Skills |
| 多任务并行 · `ai-parallel` | 3 | Git Worktree、Swarm、子代理、上下文隔离与冲突处理 |

[AI × SaaS 与工程化](profiles/ai-saas-engineering) 和 [工具与并行](profiles/ai-tools-parallel) 两套规则分别负责匹配、打分和写作，默认门槛 7 分。来源类别控制配额，日报按两套规则分节。HN 抓取前 40 条，最低 80 分，在两套规则中自动匹配。保留上游五套内置规则。

## 配置 GitHub Secrets

进入仓库 **Settings → Secrets and variables → Actions → New repository secret**。只需配置用到的项目，不要把密钥写入仓库、Issue、工作流参数或截图。

| 名称 | 用途 |
| --- | --- |
| `OPENAI_API_KEY` | 主模型 [gpt-5.4-mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini)，使用 OpenAI API 密钥 |
| `GOOGLE_API_KEY` | 备用模型 [gemini-3.8-flash](https://ai.google.dev/gemini-api/docs/models/gemini-3.8-flash)，使用 Gemini API 密钥 |
| `HORIZON_WEBHOOK_URL` | 可选。钉钉自定义机器人给出的完整 HTTPS 地址，包含 access_token。留空只发布网页和 RSS |
| `DINGTALK_WEBHOOK_SECRET` | 可选。加签模式填写完整的 SEC 开头密钥。关键词模式留空，并在机器人安全设置中添加关键词 `Horizon` |
| `GITHUB_TOKEN` | GitHub Actions 自动提供，供 Releases 读取和归档使用，无需手动创建 |

模型密钥至少填一个。运行时 [配置脚本](scripts/prepare_ci_config.py) 会从 [模板](data/config.github.json) 移除密钥缺失、空白或含空白的模型，两个都无效时明确退出。生成的 `data/config.json` 仅保存环境变量名。离线检查无法判断账户是否有权限、余额或可用配额。

[模型客户端](src/ai/client.py) 按 `ai.models` 的顺序逐次尝试。两把密钥都有时先请求 OpenAI，遇到网络错误、限流、鉴权或额度错误、服务端错误或空响应时尝试 Gemini。仅设置 `GOOGLE_API_KEY` 时直接使用 Gemini。上述变量名同时适用于 GitHub Actions 和本地脚本，无需额外配置别名。请求参数错误或模型不存在等错误通常不会触发回退。

## 手动首跑

1. 确认 **Settings → Pages → Build and deployment → Source** 选择 **GitHub Actions**。站点首次部署只发布首页和空 RSS，无需密钥。使用自己创建的副本时，先调整站点地址、模板链接与工作流提交身份，再推送站点文件以建立 `gh-pages` 分支。
2. 建议先只配置一把模型密钥，留空钉钉地址。进入 **Actions → Daily Horizon Summary → Run workflow**，选择 `main`，`hours` 保留 **24** 或输入 1 到 168 的整数。点击运行会调用真实模型，可能产生费用。
3. 在运行记录检查生成、归档、站点构建和部署。打开首页、当期链接及 RSS 核对。没有新候选时保留历史。模型配置失败时不会替换已有站点。
4. 确认公开内容后再启用钉钉。每次运行生成新日报时会向配置的群发送一条中文 Markdown。同一天重跑会更新同一日期的页面，可能再次发送。按[钉钉安全设置](https://open.dingtalk.com/document/dingstart/customize-robot-security-settings)选择关键词或加签。加签仅对官方机器人端点生效，每次发送重新计算毫秒时间戳和签名。通知失败不阻断部署。消息正文使用 `#{summary?limit=12000&split=---}` 分段截取，并附当期原文和[日报首页](https://rraionrraionsz.github.io/horizon-radar/)链接。

## 发布与去重

[工作流](.github/workflows/daily-summary.yml) 在每天 UTC 00:00（北京时间 08:00）计划运行，实际启动时间取决于 GitHub 调度。日期用 UTC。模型输出和原文链接会公开，请仅使用公开信源。自动扫描会拦截常见敏感信息，仍需定期检查来源和内容。

- 先从 `gh-pages/_posts` 恢复日期命名的 Markdown 到 `data/summaries/`。过去 7 天已报道的链接会被过滤，同日重跑不受影响。分析阶段合并同主题条目，补充背景时用 `history_search` 查询旧日报。
- 将 `docs/` 增量保存到 `gh-pages`，保留旧文。由于 [GITHUB_TOKEN 推送不会自动触发 Pages 构建](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site)，同一工作流读取完整分支，构建 Jekyll、检查并上传站点，再由 [deploy-pages](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages) 发布。
- 推送站点模板或工作流变更时只重建站点，跳过模型与推送。工作流隔离生成与通知，关闭原始生成日志，避免第三方错误回显敏感内容。

## 本地验收

使用 Python 3.12 与 uv，在干净的仓库目录执行。下列模拟值只用于预览，命令不会发送机器人消息。配置脚本会写入本地 `data/config.json`，有自定义配置时请先备份。

```bash
uv sync --frozen --extra dev
uv run --frozen --extra dev pytest
export GOOGLE_API_KEY=mock-google
export HORIZON_WEBHOOK_URL='https://oapi.dingtalk.com/robot/send?access_token=mock'
python scripts/prepare_ci_config.py
uv run --frozen horizon-webhook --dry-run
python scripts/pages.py check docs
unset GOOGLE_API_KEY HORIZON_WEBHOOK_URL
```

## 致谢与许可

基于 [Thysrael/Horizon](https://github.com/Thysrael/Horizon/tree/570e8677a47a4dc12c54f22a9a46e44db354f1db) 的 MIT 授权源码独立初始化，保留[原始 LICENSE](LICENSE)及内置规则。感谢上游贡献者与各信源作者。原文版权归各自作者所有，模型摘要可能出错，请查阅原始材料。
