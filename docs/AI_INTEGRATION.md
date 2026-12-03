# AI 软件调用工作台

安装版用户可直接点击工作台顶部「MCP 接入」下载包含实际安装路径的 stdio 配置，或复制本机 Streamable HTTP 地址；stdio 会自动启动服务，无需另装 Python。完整步骤见 [桌面安装与 MCP](DESKTOP_INSTALLATION.md)。以下源码部署接入方式继续可用。

本机工作台提供 HTTP API、OpenAPI 和 MCP stdio 三种入口。它们复用同一服务和任务记录，不需要向调用方传递模型 API key。支持 MCP 的本机客户端可注册工具；支持自定义 HTTP 工具的客户端可按 OpenAPI 配置。

## MCP

先安装 MCP 桥接依赖（和工作台使用同一虚拟环境）：

```bash
uv pip install --python .venv/bin/python -r requirements-mcp.txt
```

把下面配置合并到 AI 客户端的 MCP 设置中，将两个路径替换为项目的真实绝对路径。路径包含空格或中文时仍按 JSON 字符串填写，不使用 shell 包装命令。

```json
{
  "mcpServers": {
    "visual-reference-hub": {
      "command": "/absolute/path/to/visual-reference-hub/.venv/bin/python",
      "args": ["/absolute/path/to/visual-reference-hub/reference_mcp.py"],
      "env": {"REFERENCE_HUB_URL": "http://127.0.0.1:8766"}
    }
  }
}
```

这是通用 `mcpServers` 配置；部分客户端使用不同外层字段，例如 VS Code 的 `servers`，应按客户端的 MCP 设置要求合并，不要覆盖已有服务器。MCP 客户端会自行启动轻量桥接进程，工作台 HTTP 服务需保持运行。

Codex CLI 可用以下命令注册；将路径替换为项目绝对路径：

```bash
codex mcp add visual-reference-hub --env REFERENCE_HUB_URL=http://127.0.0.1:8766 -- '/absolute/path/to/visual-reference-hub/.venv/bin/python' '/absolute/path/to/visual-reference-hub/reference_mcp.py'
```

Claude Code 使用用户级配置，供各项目使用：

```bash
claude mcp add --scope user --transport stdio visual-reference-hub --env REFERENCE_HUB_URL=http://127.0.0.1:8766 -- '/absolute/path/to/visual-reference-hub/.venv/bin/python' '/absolute/path/to/visual-reference-hub/reference_mcp.py'
```

Claude Desktop 将上面的 JSON 合并到 `~/Library/Application Support/Claude/claude_desktop_config.json`，然后重新启动 Claude。Codex 和 Claude Code 在新会话或刷新 MCP 后加载工具；已经进行中的对话不保证即时刷新。可以分别用 `codex mcp get visual-reference-hub` 和 `claude mcp get visual-reference-hub` 核对注册。[MCP 本机服务器说明](https://modelcontextprotocol.io/docs/develop/connect-local-servers)、[Claude Code MCP 文档](https://code.claude.com/docs/en/mcp) 提供客户端配置细节。

桥接提供状态查询、创建搜集任务、列出及查询任务、取消任务、读取 Eagle 合集、视觉搜索、精准筛选、保存用户反馈、导入既有记录和获取导出链接。它不提供读取或更改密钥的工具。

复用已有收藏时调用只读工具 `search_eagle_items(query, library_key="", limit=60, offset=0)`，查找当前 Eagle 素材库中不同合集的图片。可先用 `list_eagle_collections` 获取 `library_key` 固定目标库；结果含每张图的 `memberships` 完整路径、`total/has_more` 匹配分页及 `truncated/scanned_count` 扫描状态。第一版为文字匹配，多个词用空格分隔并同时满足；最多扫描 2,000 条原始记录。该工具不创建采集任务、不调用模型、不写入素材库。HTTP 对应 `GET /api/eagle/search?q=包装&limit=60&offset=0`。

从搜索结果读取原合集时，可把同一 `library_key` 传给 `get_eagle_collection(folder_id, limit=60, offset=0, library_key="")`；HTTP 合集详情同样支持 `?library_key=...`。这样搜索后切换 Eagle 素材库会拒绝旧目标，而不会打开其他库的同编号文件夹。

图片或图文结合搜索按下列顺序调用：

1. `upload_reference_image(local_path)` 上传本机图片，取得有效期 1 小时的 `image_id`。只传真实本机文件路径，不传远程 URL 或 base64；上传不调用模型。
2. `visual_search_references(image_id=..., text="复古咖啡包装", targets=["eagle"], library_key=...)` 优先获取本地结果。只填 `text` 为文字搜索，只填 `image_id` 为以图搜索，两者都填为图文搜索；可选 `crop={"x":0.1,"y":0.1,"width":0.6,"height":0.6}` 使用原图 0–1 比例。
3. 用户需要外部灵感时在 `targets` 中加入 `external`，明确 `ai_mode="api"` 或 `"codex"` 和 `sources`。先返回本地结果，调用 `get_visual_search(search_id)` 等待外部结果及关键词，不能重复创建同一次查询。
4. 编辑搜索词时调用 `retry_visual_external(search_id, keywords=["retro coffee packaging"])`，跳过关键词规划；若启用了精准筛选，仍会调用模型复核候选。模型失败时可补充 `text`，省略或清空 `keywords` 后重试所选模型；本地 Eagle 结果始终保留。
5. 只把用户选定的外部图片原始 ID（1–600 个）传给 `import_visual_to_eagle(search_id, result_ids=[...], folder_id=..., subfolder_id=..., library_key=...)`。新合集使用 `folder_name`；本地结果已经在 Eagle，不重复导入。

默认只搜索 Eagle，不自动导入。外部增强使用模型额度，并将查询图（或裁剪图）与文字发送给所选 API/Codex；没有公开图片托管 URL。显式 `keywords` 或 `source_urls` 跳过关键词规划；启用 `precision.enabled=true` 后，候选复核仍产生模型用量，并发送参考图、反馈样本和候选图。当前本地召回使用 Pillow 特征，最多检查 2,000 条素材记录；`scanned_count/candidate_count/visual_count/skipped_count/truncated` 分别代表原始记录数、唯一图片记录数、成功特征数、原图不可用数及是否尚未覆盖全库。不能把扫描记录数当作视觉覆盖数，也不能声称已使用 CLIP 或平台原生反搜。

图片比较采用约 20 秒的单次预算，超出后返回当前结果。`unprocessed_count` 单独表示尚未比较的素材，`truncated=true` 会标明覆盖不完整；后续搜索复用内存特征缓存。`thumbnail_count/original_count` 区分成功使用 Eagle 缩略图和原图的数量，两者之和为 `visual_count`。

视觉搜索 envelope 存于内存、1 小时内有效，服务重启后不可继续读取；外部搜集 job 的下载图片、收藏和反馈持久保存。查询结果同时返回 `external_job_id`，可沿用普通 job 工具查询或导出。HTTP 对应 `POST /api/reference-images`、`POST/GET /api/visual-searches`、`POST /api/visual-searches/{id}/external`、`POST /api/visual-searches/{id}/cancel`、`POST /api/visual-searches/{id}/feedback` 和 `POST /api/visual-searches/{id}/import-eagle`，完整字段见 README 与 OpenAPI。

### 自动批次与停止（0.12.0）

`search_references` 和 `visual_search_references` 接受严格整数 `batch_count`（1–10，默认 1）；`retry_visual_external` 可修改本轮批次数，省略保留原值，重新开始一轮外部搜索并保留本地结果及既有反馈规则。布尔值、小数、数字字符串不作为批次数接受。创建一次后轮询同一 ID，不用多次创建任务模拟批次。

普通任务的 `limit` 仍为每批目标 1–60；视觉 `limit` 保持 1–200，本地 Eagle 按原值召回一次，外部每批使用 `min(limit,60)`。精准筛选的每批候选预算为 `min(60, 每批目标 × candidate_multiplier)`，仅对去重后的新图调用模型；最终匹配目标上限为每批目标乘批次数，作者/作品多样性约束作用于全部累计结果。下载候选、匹配图片与已导入图片分别统计。

```text
search_references(brief="复古咖啡包装", limit=24, batch_count=3, ai_mode="none", eagle_import=false)
visual_search_references(text="复古咖啡包装", targets=["eagle","external"], limit=200, batch_count=3, ai_mode="none")
get_visual_search(search_id=...)
retry_visual_external(search_id=..., batch_count=2)
cancel_visual_search(search_id=...)
```

停止普通任务使用 `cancel_job(job_id)`；停止视觉搜索使用 `cancel_visual_search(search_id)`，HTTP 分别为 `POST /api/jobs/{id}/cancel`、`POST /api/visual-searches/{id}/cancel`。视觉取消也覆盖尚无 `external_job_id` 的排队和规划阶段，返回现有 envelope，不创建新任务。`cancel_requested:true` 是取消意图，`status` 保持原进行中阶段，需继续 `get_job/get_visual_search` 查询至 `cancelled`；有界网络或模型请求可能仍在结束过程中。已保存图片和已复核结果保留，取消不自动导入 Eagle。普通任务在正常或部分完成后仅统一导入通过筛选的图片；视觉仍使用选择性导入。

普通 job 公开 `batch_count`、`result_limit` 及 `batches`；视觉 envelope 公开 `external.batches`。`batches` 包含 `current/completed/total/stop_reason/history`，历史每条仅有 `index/status/saved/duplicates/accepted/pending`，后两项为当时累计快照。停止原因为 `completed/sources_exhausted/no_new_results/model_error/failed/cancelled`；尚未结束时为空。MCP 仅投影这些安全状态和计数，不返回采集器私有游标、Cookie、路径或错误正文。视觉外部与待确认/已排除结果最多各返回 600 项，本地仍最多 200 项。

批次只使用当前采集路线中已验证的页码、游标及尚未消费候选；没有可靠后页接口的路线（包括当前 X 搜索）消费现有候选后结束。读完、无新增或访问受限会提前停止该来源，不重复第一页、换关键词或扩大指定作者/作品/画板范围。不能把模拟分页回归解释为真实平台可稳定连续返回 600 张。

只读工具的 `limit` 保留分页含义：`get_job/get_eagle_collection` 每页最多 60，`list_jobs` 最多 50，`search_eagle_items` 最多 200，与搜索批次数无关。旧普通任务缺少批次字段时按单批理解。

### 指定来源与精准筛选

MCP 的 `search_references`、`visual_search_references`、`retry_visual_external` 均接受可选 `source_urls`、`precision`、`discover_following`、`max_following_authors`。旧调用省略这些字段时保持原行为，精准筛选默认关闭；网页默认值不代表 API/MCP 默认值。

`source_urls` 最多 10 项，必须同时在 `sources` 中选择对应图源。支持 Pixiv 作者/作品、Behance 作者/作品、ArtStation 作者/作品、Pinterest 的 `pinterest.com` Pin/画板、X 公开帖子、小红书笔记/分享链接和抖音作品/分享链接；小红书完整笔记链接必须保留 `xsec_token`，不接受任意网站。关注扩展目前仅支持 ArtStation 作者，`discover_following` 默认 false，`max_following_authors` 默认 3、范围 1–10，固定一层，每个作者最多抽样 6 张。公开来源不可访问时会显示失败或部分结果；提供链接不保证实时可采，也不会在该平台失败后改做全站搜索。具体限制与实测情况见 [README 图源范围](../README.md#图源范围)。

以下是调用 `visual_search_references` 的参数示例；把作者链接换成用户指定的实际主页：

```json
{
  "text": "寻找大字排版与低饱和配色的平面设计",
  "targets": ["external"],
  "sources": ["artstation"],
  "source_urls": ["https://www.artstation.com/jama"],
  "ai_mode": "api",
  "limit": 12,
  "discover_following": true,
  "max_following_authors": 2,
  "precision": {
    "enabled": true,
    "focus": ["layout", "color", "typography"],
    "must_have": "平面设计，文字清晰",
    "exclude": "人物摄影、金属立体字",
    "min_score": 80,
    "max_per_author": 4,
    "max_per_project": 2,
    "candidate_multiplier": 2
  }
}
```

`focus` 可选 `subject/composition/layout/color/typography/texture`，分别为主体、构图、版式、配色、字体、质感；默认比较后四项。`must_have`、`exclude` 各最多 1,200 字。`min_score` 为 0–100，默认 70；每作者/项目上限均为 1–60，默认 4/2；`candidate_multiplier` 为 1–3，默认 2，每个搜索批次的下载候选不超过 60。候选不足时不会自动放宽条件，模型分数不代表校准后的匹配概率。

有上传参考图时，用 `images` 逐张指定用途，例如：

```json
{
  "images": [
    {"image_id": "上传所得的第一个ID", "role": "positive", "focus": "只参考排版"},
    {"image_id": "上传所得的第二个ID", "role": "negative", "focus": "避开这种金属质感"}
  ]
}
```

这些是加入调用参数的片段，ID 必须替换为上传返回的 32 位值。最多 4 张查询图，`role` 默认 positive，`focus` 最多 200 字；可同时指定每张的 `crop`。反例不会加入本地 Eagle 或外部关键词规划的正向图像输入；精准复核会同时看正例、反例与候选。每次模型复核调用最多 6 张候选、8 张参考样本，原查询图优先，其余位置使用最近反馈样本。

读取 `get_visual_search` 时，MCP 的 `external.items` 是可接受结果，`review_results` 保留待确认和已排除项；`precision` 返回 `accepted_count/rejected_count/pending_count/candidate_count` 等计数。图卡记录包含 `selection_status`、`selection_reason` 和 `precision_review`，后者含分数、分维度分数、理由及违反条件。普通任务的 `get_job` 同样返回筛选状态。未复核或证据不足归待确认，低分或违反必须条件/排除项归已排除。

用户明确表达喜欢、不喜欢或撤销后，调用：

```text
set_visual_feedback(search_id=..., result_id=..., vote="dislike", reason="版式太挤")
retry_visual_external(search_id=..., precision={"min_score":85})
```

`vote` 为 `like/dislike/none`。`like` 是人工保留，可覆盖自动筛选与作者/项目限额；`dislike` 排除；`none` 撤销。反馈本身不调用模型、不写入 Eagle，不应由调用方擅自代替用户填写偏好。下次重搜会使用这些反馈；这不是跨项目的长期偏好模型。CLI/MCP 的重搜仅在传入精准条件时先读取当前配置并合并补丁，未提及的条件保留；例如只改最低分不会清空排除项或关闭筛选。MCP 查询和反馈都沿用搜索记录的一小时有效期。

### CLI 同类入口

下面的视觉命令调用运行中的本机服务；将 `SEARCH_ID`、`RESULT_ID` 换成实际返回值：

```bash
./.venv/bin/python reference_cli.py visual-search --source artstation --source-url 'https://www.artstation.com/jama' --target external --ai api --precision --focus layout --focus color --must-have '平面海报' --exclude '人物摄影' --min-score 80 --discover-following --max-following-authors 2 --wait
./.venv/bin/python reference_cli.py visual-feedback SEARCH_ID --result-id RESULT_ID --vote dislike --reason '版式太挤'
./.venv/bin/python reference_cli.py visual-retry SEARCH_ID --min-score 85 --batch-count 2 --wait
./.venv/bin/python reference_cli.py visual-cancel SEARCH_ID --wait
```

`--source-url`、`--focus` 可重复；`--no-precision` 关闭筛选，`--no-discover-following` 关闭关注扩展。新建时提供 `--must-have/--exclude/--focus/--min-score` 中任一项会启用精准筛选，除非显式传入 `--no-precision`；重搜只修改给出的字段，原来关闭筛选时可用 `--precision` 打开。CLI 的图片 `role/focus` 逐图设置目前使用网页或 MCP；CLI `--focus` 指整次筛选维度。

`run`、`visual-search`、`visual-retry` 均支持 `--batch-count 1..10`。新建默认为 1，重搜省略保留原值。`visual-cancel SEARCH_ID` 请求停止；加 `--wait` 等待确认，超时返回码 2 后可用 `visual-show SEARCH_ID --wait` 继续查询。

普通 `run` 也支持上述精准/来源/关注参数，但默认会自动导入 Eagle；只预览时添加 `--no-eagle`。`--request-file` 仍按完整 `NewJob` JSON 执行；使用它时其他任务字段参数不覆盖文件内容。视觉搜索始终需要后续 `import-visual-eagle` 才写入 Eagle，且仅接受匹配或人工确认的图片。

可以这样向已接入的 AI 发出请求：

> 调用 visual-reference-hub，搜集 12 张咖啡包装参考，重点看复古配色和大字号排版。使用 Pinterest 和模型 API，导入 Eagle 的「咖啡包装」合集。返回任务 ID，查询完成状态后报告实际图片数量和未完成部分。

创建任务会立即返回 ID。调用方随后查询进度，不能不断重发创建请求。`ai_mode=api/codex` 会使用相应模型额度；`eagle_import=true` 会写入真实素材库。只下载图片时明确使用 `ai_mode=none`、`eagle_import=false`。

## HTTP 与 OpenAPI

API 基础地址：`http://127.0.0.1:8766`。OpenAPI：`http://127.0.0.1:8766/openapi.json`。在线说明：`http://127.0.0.1:8766/docs`。

建议调用方按顺序执行：

1. `GET /api/status`：确认服务、模型配置、Eagle 状态和支持图源。
2. `POST /api/jobs`：按需求创建一次任务，保存返回的 `id`。
3. `GET /api/jobs/{id}`：每 3–5 秒查询，等待 `complete/partial/failed/cancelled`；`cancel_requested:true` 时仍需等待停止确认。
4. 核对 `source_results/warnings/items/eagle`，明确候选、已下载、已分析和已入库的区别。
5. 按需读取 `/api/jobs/{id}/manifest.json` 或 `/api/jobs/{id}/export.zip`。

请求例子：

```json
{
  "brief": "咖啡包装参考，复古配色与大字号排版",
  "sources": ["pinterest"],
  "limit": 12,
  "batch_count": 1,
  "ai_mode": "api",
  "eagle_import": true,
  "eagle_folder_name": "参考图_咖啡包装"
}
```

来源目前为 `pinterest/huaban/artstation/behance/x/pixiv/xiaohongshu/douyin`。`source_urls` 选填，支持范围见上文；另支持花瓣画板链接，如 `https://huaban.com/boards/97628846`，同时选择 `sources:["huaban"]`。小红书和抖音需要先启动本机采集服务并完成平台登录；小红书只取笔记图片，抖音取图集图片和视频封面，不下载视频。提供某平台链接时该平台仅采集指定来源。`POST /api/jobs`、`POST /api/visual-searches` 都接受上例的完整 `precision` 对象。后者的 `images` 支持正反例与用途，反馈接口为 `POST /api/visual-searches/{id}/feedback`，请求字段为 `result_id/vote/reason`。

直接调用 HTTP 重搜接口时，省略 `precision` 可保留原设置；传入时会作为一份新的筛选配置，未提供的子字段使用默认值。若只修改某一项，应先 `GET /api/visual-searches/{id}`，把返回的 `query.precision` 与修改项合并后提交；CLI/MCP 已处理这一合并。采集限制见 README，不应把模型配置或图源接口返回成功解释为图片已采集。

## 本机范围

该地址用于同一台电脑的桌面客户端和本机进程。云端 AI 服务、手机或另一台电脑的 `127.0.0.1` 指向它们自己，无法直接连接本机工作台。普通网页 AI 也受浏览器跨域限制，需要其支持的 MCP 或本机插件桥接。此部署没有公开公网入口。

重启客户端或刷新 MCP 工具列表后即可发现工具。若连接失败，先用 `local_service.py status` 和 `/api/status` 检查常驻服务，再核对 JSON 绝对路径及 MCP 依赖。


## 想法优化预览（0.10.0）

`POST /api/idea-optimizations` 创建独立异步文字优化预览。最小请求如下，不开始搜索或写入 Eagle：

```json
{"text":"纸箱和宠物相关的设计参考", "ai_mode":"api"}
```

`ai_mode`可为`api`或`codex`，独立于后续搜索选择。可选`sources`、`keywords`、`source_urls`、`focus`、`must_have`、`exclude`传递当前条件；`instruction`（最多1000字）和`previous_plan`用于继续调整。输入text最多5000字，sources/focus空列表允许模型建议；source_urls需是工作台支持的来源链接。

创建响应包含`id/status/ai_mode/result/error/ai_request_count`；`GET /api/idea-optimizations/{id}`轮询，`POST /api/idea-optimizations/{id}/cancel`停止。状态为queued/running/complete/failed/cancelled。结果固定为`optimized_text`（1–200字）、`keywords`（2–10个，包含中文和英文，各最多120字）、`sources`、`must_have`、`exclude`、`focus`、`explanation`和`assumptions`。指定链接所属平台会保留在建议范围。客户端应先展示并允许修改，明确选择应用后才填入后续搜索请求。

接口不保存密钥、不建立聊天线程、不附带参考图片。任务内存保存1小时，服务重启后不可恢复；对404停止轮询并允许重新生成。最多4个排队/执行任务、50个历史预览，超额返回429。模型失败不自动换通道。本机Codex请求计数为逻辑调用次数，不包含CLI内部的格式重试。CLI/MCP尚未增加该预览的专用命令，可使用此HTTP接口。

## Pixiv（0.11.0）

使用 `sources:["pixiv"]`。`source_urls` 可指定 `https://www.pixiv.net/artworks/63625443` 或 `https://www.pixiv.net/users/2188232`；省略时使用需求或搜索词搜图。多图计入图片限额，作者插画/漫画分区保留范围。关键词、作品和作者均经过真实匿名下载验证，但可用性仍取决于网络与平台。

`POST /api/jobs`、`POST /api/visual-searches`、`POST /api/visual-searches/{id}/external` 可选 `pixiv_cookies` 本机 Netscape 文件路径。MCP 的 `search_references/visual_search_references/retry_visual_external` 支持同名参数；CLI 三类搜索命令使用 `--pixiv-cookies`。不返回登录内容或把路径写入公开任务/搜索结果。未提供时可用服务环境 `PIXIV_COOKIES`；不要把 Cookie 明文当路径传入。普通下载验证用 `ai_mode:"none",eagle_import:false`，精准筛选仍需要模型。

## 手动一键导入

`POST /api/jobs/{id}/eagle/selection` 需要 `result_ids:["当前任务图片ID"]` 和严格布尔值 `confirm_selection:true`。这表示用户明确保留并导入这些图片，只将所选项记为人工喜欢后交原Eagle worker；不调用模型，也不把其他待确认/排除项加入导入。ID须全部属于当前任务，空/未知ID、采集或导入中的任务、切库或更改已绑定目标会拒绝。返回queued和本次数量，随后GET任务查询Eagle确认结果。重复请求复用同步状态。旧 `/api/jobs/{id}/eagle` 兼容可选字段，省略时仍仅导入匹配项。
