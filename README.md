# AI 技术知识库

[浏览项目库（GitHub Pages）](https://insistgang.top/ai-knowledge-base/) · [OPS 镜像（国内）](https://ops.insistgang.top/kb/) · [阅读一条技术分析](https://insistgang.top/ai-knowledge-base/#read=https%3A%2F%2Fgithub.com%2Fmilvus-io%2Fmilvus) · [离线查询](#离线查询) · [采集与审核](#采集与审核)

从 GitHub 收录 AI 开源项目，整理成可检索的中文技术笔记。每条笔记都能回到原始仓库和对应的 JSON 记录。网页、命令行和 MCP 共用按来源地址去重的项目视图。

[![AI 技术知识库首页，展示项目检索、收录趋势和标签筛选](docs/images/project-index.png)](https://insistgang.top/ai-knowledge-base/)

## 试一试

想找支持 HNSW 的向量数据库？按 `/` 聚焦搜索框，输入 `向量 HNSW`。网页要求两个词都命中，允许它们出现在不同字段。选择「评分从高到低」，打开项目查看命中位置、技术亮点和评分依据。

- 点日期柱查看当天收录，重复点击可取消。时间按 UTC 统计，近 7 天或 30 天以最新收录日为终点。
- 搜索 `rag` 会匹配包含这三个字母的文本。点「精确筛选 #rag」只看打过该标签的项目。标签统计合并大小写和全半角差异，原记录保持不变。
- 在阅读窗口用左右方向键切换项目，按 Esc 或浏览器后退返回原结果。「复制链接」生成公开条目链接，不包含搜索词或书签。
- 点书签加入「稍后读」。书签只保存在当前浏览器，禁用本地存储时仅在本页有效。
- 「采集记录」分别展示全库去重情况、当前匹配项目的评分分布和最近一批模型成本。

<details>
<summary>查看阅读界面</summary>

![阅读窗口中的关键词高亮、技术亮点、评分依据和原项目入口](docs/images/project-reader.png)

截图取自 2026-12-27 的数据快照。项目数量和检索顺序随采集更新。

</details>

## 离线查询

克隆后直接打开 [index.html](index.html) 即可离线阅读。也可用 Python 3.10 及以上版本查询，无需安装第三方库或配置模型密钥。

```bash
git clone https://github.com/insistgang/ai-knowledge-base.git
cd ai-knowledge-base
python3 browse.py
python3 browse.py --search "向量 HNSW" --match-all --limit 3
python3 browse.py --search "agent" --tag rag --min-score 7 --limit 5
python3 browse.py --article github-20261227-weaviate-weaviate
```

命令行和 MCP 默认按命中的词数占比排序。加 `--match-all` 可切换为网页的全词匹配方式。多词以空格分隔，`--tag` 精确匹配标签，`--min-score` 限定最低相关性评分。非空关键词查询返回以下字段。

| 字段 | 含义 |
| --- | --- |
| `matched_total` | 截断前的匹配数 |
| `total`、`items` | 实际返回的数量和条目，默认 5 条，最多 50 条 |
| `search_score` | 该条目命中的查询词比例，范围 0–1 |
| `relevance_score` | 采集时模型对技术主题相关性的评分，范围 1–10 |

读取完整条目时请使用本次检索结果中的 `id`。同一项目被重新收录后，最新 ID 可能变化。不存在的 ID 退出码为 1，参数错误为 2。

### MCP

运行 `python3 mcp_knowledge_server.py` 启动标准输入输出服务。提供 `search_articles`、`get_article`、`knowledge_stats` 三个工具。用一行 JSON-RPC 请求即可验证查询。

```bash
echo '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"search_articles","arguments":{"keyword":"向量 HNSW","match_all":true,"min_score":7,"limit":3}}}' | python3 mcp_knowledge_server.py
```

## 采集与审核

生产入口是 [LangGraph 工作流](pipeline/workflow_graph.py)。每日采集由阿里云 `systemd timer`（[run_server_collect.sh](scripts/run_server_collect.sh)）按北京时间 0 / 5 / 10 / 15 / 20 点（5h 额度刷新点）调度（当天已成功采集自动跳过，额度不足则不写启发式占位文章），完成后同步刷新 `https://ops.insistgang.top/kb/` 并自动推送回 GitHub，由 [deploy-dashboard.yml](.github/workflows/deploy-dashboard.yml) 自动更新 `https://insistgang.top/ai-knowledge-base/`。[每日任务](.github/workflows/daily-collect.yml) 保留为云端手动兜底入口。下图省略空批次与异常处理。

```mermaid
flowchart LR
  A[计划] --> B[采集与去重] --> C[模型分析] --> D{逐条审核}
  D -->|通过| E[整理] --> F[规则检查]
  D -->|可修订| G[修订] --> D
  D -->|需人工判断| H[待审记录]
  F -->|通过| I[JSON 归档]
  F -->|需人工判断| H
  I --> J[去重视图]
  J --> K[网页]
  J --> L[命令行与 MCP]
```

- **采集策略**采用 5 组周轮换查询（每组 3 条细分 AI 工程主通道 + 1 条近 90 天新建高增速黑马通道），统一附加 `fork:false archived:false pushed:>=90天`，结合历史入库与 7 天待审冷却去重、Round-Robin 均衡抽样和缺额自动翻页；前置过滤 `awesome-*` 纯列表与无简介仓库，搜索接口支持 `GITHUB_TOKEN` 认证，README 摘录跳过徽章/目录/赞助商段落。
- **采集质量**按五维审核分判断，代码重算加权分，达到 7.0 才通过模型审核；额度不足或模型降级时不写启发式占位文章。「已审核」表示采集工作流的状态，不能替代人工核对。
- **阅读评分**衡量项目和知识库主题的相关性，独立于审核分及 GitHub 星数。摘要、评分依据和风险分析均应对照原始项目核实。
- **历史数据**保留在 [knowledge/articles](knowledge/articles/)。[读取逻辑](pipeline/article_store.py) 按规范化来源地址保留最新条目。重复 ID 会阻止通过审计，历史重复地址只折叠展示。
- **范围**当前生产任务专注采集 GitHub AI 开源项目。

### 本地开发

采集和审核使用 Python 3.12。以下测试和构建命令读取现有数据，无需付费模型。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest
node --test tests/dashboard.test.cjs
python hooks/validate_json.py knowledge/articles/*.json
python hooks/audit_corpus.py knowledge/articles/*.json --fail-on-duplicate-id
python hooks/check_quality.py knowledge/articles/*.json
python reports/generate_dashboard.py
```

阅读界面源码位于 [dashboard/](dashboard/)。修改后运行生成器，同时更新 [reports/index.html](reports/index.html) 和 [reports/dashboard.html](reports/dashboard.html)。这两份文件内嵌样式、脚本和数据，可独立打开。`dashboard-data` 是 OPS 读取的公开数据入口。仓库根目录的 HTML 跳转到最新生成页。

可选的浏览器测试依赖 Playwright 和 Chromium。

```bash
npm install --no-save --package-lock=false playwright
npx playwright install chromium
node --test tests/reader.browser.cjs
```

### 运行一次采集

先将 [.env.example](.env.example) 复制到本机 `.env` 并配置所选模型。以下两条命令都会联网，可能产生模型费用。`--dry-run` 跳过归档写入。请勿把密钥提交到仓库。

```bash
python -m pipeline.workflow_runner --sources github --limit 3 --dry-run
python -m pipeline.workflow_runner --sources github --limit 5
```

[角色定义](agents/) · [采集质量规范](specs/v5-collection-quality-acceptance.md) · [数据完整性](specs/v6-production-integrity.md) · [阅读与检索验收](specs/v7-reading.md)

## 许可证

MIT
