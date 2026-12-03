# 自动批次搜索 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal:** 每批不超过 60 张，按设定次数自动续搜、跨批去重、累计展示并可停止。

**Architecture:** 继续使用同一个持久化 job；现有单批下载/筛选流程由批次协调器驱动。每来源使用私有 continuation 字典及未用候选缓冲，复用规划、下载安全边界和模型传输；网页和 CLI/MCP 传递 batch_count。

**Tech Stack:** Python 3.12、FastAPI/Pydantic、httpx、Pillow、原生 JavaScript、pytest、Playwright。

**Spec:** `docs/superpowers/specs/2026-10-27-batch-search-design.md`

## Global Constraints

- `batch_count` 严格整数 1–10、默认 1；`limit` 保留单批最多 60。
- 精准筛选每批候选不超过 60，只复核新增图片；累计结果和作者/作品多样性在任务范围选择。
- 不扩展指定来源范围，不通过重复第一页或改变关键词冒充续搜，不重新启用被限流/拒绝的来源。
- 本地 Eagle 仍只召回一次；取消不自动入库，保留已有结果。
- 当前生产从本项目路径运行（已由 PID 96034 命令行验证），旧交接的其他源码目录已过时。
- 保留已有未提交改动；本轮不提交、推送、变更凭据和系统网络设置。

## Review Focus

1. 同一页重复和页内尚未消费的作品不能漏掉或反复付费筛选（任务 1/2）。
2. 取消排队和模型规划时仍没有 external_job_id，也必须禁止后续创建任务（任务 2）。
3. 后续批次失败时仍可看到和收藏先前成果（任务 2/3）。
4. 同一来源跨批触发 CDN 防护后不能在下一批重试（任务 1/2）。
5. 旧无批次字段请求、仅本地 Eagle、CLI/MCP 分页字段保持原语义（任务 2/3/4）。

## 执行记录

- 原始源码备份：`/var/folders/kd/68qgk4cs3js2bnn4tff4j3mw0000gn/T/reference-batch-20261027-imk0d57l/before`。
- 默认 pytest 会搜入 data 内的旧证据源码；全套回归显式指定 `tests`，不修改历史数据。
- 用户已经选择上一轮具体提出的自动批次方案；按该授权推进，默认值属于可逆的实施选择。
- 独立设计审查已完成。两项实施裁定：视觉 limit 仍 1–200，本地沿用、外部每批截到 60；来源提前结束的 partial 成果可沿原行为自动导入，cancelled/failed 不自动导入。

### Task 1: 图源续搜

**Files:** 新增 `batch_collectors.py` 和 `tests/test_batch_collectors.py`，必要时修改 `collectors.py`、`pixiv_collector.py`、`huaban_browser.py`、`source_discovery.py` 及其现有测试。

**Interfaces:** `search_source(source: str, queries: list[str], limit: int, settings: dict | None = None) -> list[Candidate]` 不变。多批传入 `settings['continuation']` 每来源可变字典；采集器维护未消费结果、页码/游标、`exhausted: bool`、`blocked: bool`。没有 continuation 的单批完全兼容。协调器以各来源 exhausted/blocked 判断是否还有下一批。

- [x] 先写失败用例：ArtStation 页码递增且不漏页内多图、Behance cursor 递进、花瓣浏览器 page 与画板 cursor、Pixiv 作品/作者/关键词接续、Pinterest 已安装库接口边界、X 无游标耗尽停止、重复页与拒绝跨批停机。
- [x] 运行 `.venv/bin/python -m pytest -q tests/test_batch_collectors.py`，确认新续搜行为失败。
- [x] 实现仅使用现有已验证端点/本机依赖的续搜，补充图源能力说明；不支持的范围明确耗尽原因。
- [x] 运行专项及原图源测试，所有通过后记录证据。

### Task 2: 任务协调与取消

**Files:** 修改 `app.py`；新增 `tests/test_batch_search.py`，扩充 `tests/test_visual_search_api.py`。

**Interfaces:** `NewJob/VisualSearchRequest/VisualExternalRetry.batch_count`；job 新增 `batch_count`、`result_limit` 和 `batches`（`current/completed/total/stop_reason/history`）。视觉 envelope 的 `external.batches` 来自 job，`POST /api/visual-searches/{id}/cancel` 取消排队/规划/采集。`cancel_requested` 为进行中取消意图，终态仍为 `cancelled`。

- [x] 写失败测试：边界、三批新增累计、跨批去重与 leftover、规划一次/仅新图模型复核、全局多样性、没有新图提前结束、来源失败隔离。
- [x] 写失败测试：已有结果可在后批轮询读取、普通及视觉取消（含无 job 的排队/规划）、单批旧请求与本地不重复。
- [x] 运行新测试确认失败，保留红灯日志。
- [x] 将原 execute_job 的单批内部循环复用为批次处理函数，新增轻量协调；不发布批间终态；停止时保留已保存文件，正常结束才汇总自动 Eagle 导入。
- [x] 接通视觉规划取消与 job 取消，轮询返回累计进度，模型错误保留先前结果并停止进一步付费请求。
- [x] 运行批次、普通任务、精准筛选和视觉 API 回归通过。

### Task 3: 网页数量、进度和停止

**Files:** 修改 `static/index.html`、`static/app.js`、必要时 `static/style.css`；新增 `tests/test_batch_ui_contract.py`。

**Interfaces:** 输入 `batch-count` 1–10 默认 1；普通/视觉/重搜 payload 均携带 `batch_count`，纯本地忽略。进度使用 Task 2 的字段，视觉取消调用 Task 2 接口。

- [x] 写行为契约测试：数量字段、两类搜索及重搜转发、每批/累计文案、正在停止不能提前报完成、清空后旧响应不覆盖。
- [x] 运行新测试观察失败，再实现控制项与停止入口。
- [x] Python UI 契约和 `node --check static/app.js` 通过。
- [x] 隔离服务桌面/手机交互验证：设两批、显示第二批累计结果、停止后已知结果仍可见。

### Task 4: CLI/MCP、文档与发布验证

**Files:** 修改 `reference_cli.py`、`reference_mcp.py`、`tests/test_reference_cli.py`、`tests/test_reference_mcp.py`、README/CHANGELOG/AI_INTEGRATION/DEVELOPMENT/仓库 skill；更新 HANDOFF.md。

**Interfaces:** `--batch-count` 转发；MCP 搜索和重搜的 `batch_count` 默认 1，新增视觉取消工具沿用 HTTP。只读 get_job 每页最多 60 保持不变。

- [x] 写并运行失败用例，验证 CLI/MCP 字段严格边界与正确转发、取消不创建重复任务。
- [x] 实现接口与中文说明，注明来源真实续搜边界、每批候选与最终匹配的区别。
- [x] 运行相关专项及 `.venv/bin/python -m pytest -q tests` 全套，Python/JS 语法与 diff 检查。
- [x] 独立审查本轮差异，修复实际缺陷并补回归；使用备份区分本轮与已有未提交工作。
- [x] 模型/Eagle 关闭的少量真实图源验证与隔离浏览器验证分开记录。
- [x] 无活动任务时安全更新 8766，前后核对原配置与 job 的哈希/数量不变；更新交接并报告使用方式及验证边界。

## 最终验证

1478 tests passed（3既有warning）；独立审查3项P2均红→绿修复。隔离桌面/手机交互与真实Pixiv两批原图验证通过；8766读回0.12.0，49任务和75保护文件不变。报告与回归证据见HANDOFF和执行记录。
