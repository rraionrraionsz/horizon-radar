# 信源与核验记录

2026-12-23 17:42–17:44 UTC 实测。以下是单次可用性快照，数量会随发布时间而变化。所有入选地址均通过公开请求验证。

## Hacker News

[topstories.json](https://hacker-news.firebaseio.com/v0/topstories.json) 返回 HTTP 200，解析 500 个 ID。按 [单条接口](https://github.com/HackerNews/API#items) 请求前 40 条，40 条均返回 HTTP 200 并解析为故事，25 条达到 80 分，其中 20 条位于当时的 24 小时窗口。归入 `code-engineering` 配额，分析规则在两套主题间选择。

## GitHub Releases

仓库和 Releases 分别请求 GitHub REST API。数量取默认第一页，正文数统计已发布、非草稿且说明非空的条目，包含预发布版本。

| 方向 | 仓库 | 仓库 HTTP | Releases API | HTTP | 解析数 | 有正文 |
| --- | --- | ---: | --- | ---: | ---: | ---: |
| ai-saas | [better-auth/better-auth](https://github.com/better-auth/better-auth) | 200 | [releases](https://api.github.com/repos/better-auth/better-auth/releases) | 200 | 30 | 30 |
| ai-saas | [stripe/stripe-node](https://github.com/stripe/stripe-node) | 200 | [releases](https://api.github.com/repos/stripe/stripe-node/releases) | 200 | 30 | 30 |
| code-engineering | [bmad-code-org/BMAD-METHOD](https://github.com/bmad-code-org/BMAD-METHOD) | 200 | [releases](https://api.github.com/repos/bmad-code-org/BMAD-METHOD/releases) | 200 | 30 | 30 |
| ai-tools | [openai/codex](https://github.com/openai/codex) | 200 | [releases](https://api.github.com/repos/openai/codex/releases) | 200 | 30 | 30 |
| ai-tools | [anthropics/claude-code](https://github.com/anthropics/claude-code) | 200 | [releases](https://api.github.com/repos/anthropics/claude-code/releases) | 200 | 30 | 30 |
| ai-tools | [earendil-works/pi](https://github.com/earendil-works/pi) | 200 | [releases](https://api.github.com/repos/earendil-works/pi/releases) | 200 | 30 | 30 |
| ai-tools | [modelcontextprotocol/servers](https://github.com/modelcontextprotocol/servers) | 200 | [releases](https://api.github.com/repos/modelcontextprotocol/servers/releases) | 200 | 30 | 30 |
| ai-parallel | [anthropics/claude-agent-sdk-python](https://github.com/anthropics/claude-agent-sdk-python) | 200 | [releases](https://api.github.com/repos/anthropics/claude-agent-sdk-python/releases) | 200 | 30 | 30 |
| ai-parallel | [langchain-ai/langgraph](https://github.com/langchain-ai/langgraph) | 200 | [releases](https://api.github.com/repos/langchain-ai/langgraph/releases) | 200 | 30 | 30 |
| ai-parallel | [gitbutlerapp/gitbutler](https://github.com/gitbutlerapp/gitbutler) | 200 | [releases](https://api.github.com/repos/gitbutlerapp/gitbutler/releases) | 200 | 30 | 30 |
| 未选入 | [cloudspannerecosystem/spannercg](https://github.com/cloudspannerecosystem/spannercg) | 200 | [releases](https://api.github.com/repos/cloudspannerecosystem/spannercg/releases) | 200 | 0 | 0 |
| 未选入 | [Thysrael/Horizon](https://github.com/Thysrael/Horizon) | 200 | [releases](https://api.github.com/repos/Thysrael/Horizon/releases) | 200 | 0 | 0 |

SpannerCG 和 Horizon 的 Releases 为空，暂不轮询。SpannerCG 仍在工程化主题中。Pi 的旧地址 `badlogic/pi-mono` 已重定向，配置使用当前仓库。

## RSS 与 Atom

feedparser 直接解析 HTTP 200 响应，条目数未按日期与分数筛选。

| 方向 | 信源 | 地址 | HTTP | 条目数 |
| --- | --- | --- | ---: | ---: |
| ai-saas | WorkOS | <https://workos.com/blog/rss.xml> | 200 | 100 |
| ai-saas | Stripe | <https://stripe.com/blog/feed.rss> | 200 | 10 |
| ai-saas | Supabase | <https://supabase.com/rss.xml> | 200 | 460 |
| code-engineering | Martin Fowler | <https://martinfowler.com/feed.atom> | 200 | 30 |
| code-engineering | Sean Goedecke | <https://www.seangoedecke.com/rss.xml> | 200 | 30 |
| code-engineering | GitHub Blog | <https://blog.github.com/feed/> | 200 | 10 |
| ai-tools | Simon Willison | <https://simonwillison.net/atom/everything/> | 200 | 30 |
| ai-tools | Model Context Protocol | <https://blog.modelcontextprotocol.io/index.xml> | 200 | 31 |
| ai-parallel | LangChain | <https://www.langchain.com/blog/rss.xml> | 200 | 100 |
| ai-parallel | GitKraken | <https://www.gitkraken.com/feed> | 200 | 5 |
