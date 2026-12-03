# 开发交接

当前版本：**0.12.0**。这是运行在本机的 Python/FastAPI 应用，前端为原生 HTML/CSS/JavaScript，无前端构建步骤。修改前先读仓库 README，并检查当前文件；个人运行配置和数据不包含在仓库中。

## 模块职责

| 文件 | 职责 |
| --- | --- |
| `app.py` | 请求模型、任务队列、搜集流程、HTTP API 和离线导出 |
| `batch_collectors.py` | 批次来源续搜适配，复用经过验证的页码/游标及私有状态 |
| `pixiv_collector.py` | Pixiv 网页接口、原图/页/作者范围、可选登录文件和来源预算 |
| `collectors.py` | Pinterest、ArtStation、花瓣、X 搜索，以及 Behance、X 公开链接采集与来源规范化 |
| `huaban_browser.py` | 专用本机 Chrome/CDP 花瓣搜索和图片下载；不读取或导出 Cookie |
| `model_api.py` | Chat Completions / Responses 的需求拆解与图片分类 |
| `model_catalog.py` | 获取、规范化并过滤兼容接口的模型列表 |
| `api_settings.py` | 本机配置和密钥来源解析，公开响应隐藏凭证 |
| `ai_engine.py` | 本机 Codex CLI 状态、任务执行与结果校验 |
| `eagle_bridge.py` | 文件夹目标解析、图片导入、读回确认和重复导入状态 |
| `eagle_collections.py` | 实际合集、图片、媒体、编辑与收藏；库切换校验 |
| `image_features.py` | 临时查询图、上传与像素限制、EXIF 清理、裁剪、Pillow dHash 和颜色特征 |
| `reference_cli.py` | 普通任务可直接运行；视觉搜索、重搜、停止使用本机 HTTP 服务 |
| `launcher.py` | 查找或启动本机工作台，浏览器打开与进程生命周期 |
| `local_service.py` | macOS 用户级常驻服务安装、状态、启停与卸载 |
| `reference_mcp.py` | MCP stdio 桥接，使用同一本机 HTTP API |
| `static/` | 需求表单、模型配置、任务记录和 Eagle 合集界面 |
| `tests/` | 模拟图源、模型与 Eagle，覆盖正常流程和失败边界 |

## 保持的行为

- `api/codex/none` 是明确的整理模式，失败后不自动切换提供方。模型配置齐全、模型目录返回或文本测试成功，都不等于视觉分类成功。
- 模型列表请求只查询目录；保留当前模型和手动填写入口，不自动保存新选择。更换接口时不能将旧接口的密钥转发到新地址，界面草稿也不得返回凭证。
- 图片下载和去重后才进行视觉分析。分析失败时保留已下载图片，显示未完成，不能生成虚构分类、来源或相关性。
- Eagle 合集界面读取当前素材库的真实文件夹、图片与收藏；任务记录自己的分类/收藏用于记录与导出，二者不是同一编辑入口。
- HTTP/MCP 的 `/api/eagle/search` 严格文字搜索读取全库图片元数据，按规范化后的标题、标签、原生备注和合集路径匹配；多个空白分隔词为 AND，使用 casefold。匹配结果按 ID 合并归属，分页和 2,000 条扫描截断为两个独立状态。搜索及其合集跳转携带 library_key，切库时拒绝继续读取旧目标。
- Eagle 4.0.0/build20240821 实测把 `item/list` 的 offset 当页号；当前搜索、概览和合集详情统一请求 `offset=0,limit=2000`，再对匹配结果做本机分页，避免遗漏 200 条之后的素材。满上限或恰好返回默认 200 条时保守提示读取可能被截断，扫描前后及返回前继续校验库路径。
- Eagle 导入须确认图片实际入库。每条记录首次导入后绑定目标库与文件夹；重试沿用原目标，不重复提交已确认图片。同目标下的新任务可通过 SHA 标记复用已有图片。
- 对 Eagle 的写入校验当前库标识；切换库或目标不匹配时停止写入。媒体读取限定在当前库的图片目录内。
- 视觉搜索的本地结果先返回，外部模型和采集在后台执行。模型失败保留本地结果，API/Codex 不静默切换；关键词编辑重搜复用同一搜索 ID，保留 Eagle 结果。显式关键词直接采集，空关键词重新调用所选模型。
- 多图请求 `images:[{image_id,crop?}]` 1–4 张，与旧 `image_id/crop` 互斥，重复 ID 及任一无效图片拒绝。查询图按顺序独立裁剪，外部模型接收全部附件；本地一次扫描、每候选一次提取，逐参考相似度取均值后与文字加权，覆盖计数不乘图片数。接口返回查询图数和逐图相似度；外部重试不改本地结果，空搜索词检查全部图片期限和裁剪文件。
- 图文模式每添加图片自动生成下一上传位，固定卡片高度，最多4张；逐张替换/移除/裁剪。切单图仅使用首张但保留其余草稿；提交前冻结全图、裁剪及描述，缓存上传ID最长55分钟后重传，清空后异步回包不得恢复已删除引用。
- 本地视觉召回只用 Pillow dHash、48-bin RGB 直方图和画幅比例；图文模式按 70% 视觉 / 30% 文字排序。文字覆盖标题、标签、备注、分类和合集路径，不能将相关度宣传为模型置信度。
- 确认素材原图路径安全后，优先从同一素材目录的 Eagle 缩略图提取特征，失败时回退原图；原图头部尺寸决定画幅。最多 4,096 项内存缓存按文件路径、修改时间与大小失效，重启后清空，不等同于第三阶段持久化视觉索引。
- `scanned_count` 为原始记录读取数，`candidate_count` 为去重后图片记录数，`visual_count` 为成功提取特征的图片数，`skipped_count` 为图片查询中原图不可用数。文字搜索显示 candidate_count，图片与图文显示 visual_count；`truncated` 必须明确说明未覆盖全库。
- 首次视觉比较受约 20 秒预算约束，保留当前结果；`unprocessed_count` 表示达到预算后尚未比较的素材，不能并入 `skipped_count`。预算中断同样置 `truncated=true`，下一次查询复用已缓存特征。该预算不保证单张图片解码或 Eagle API 请求恰在 20 秒内完成。
- 视觉搜索本地收藏调用 Eagle 原生收藏接口；外部收藏写入普通 job 持久化记录。选择导入仅接受该次外部 job 的原始 result ID；不能信任客户端提交任意图片或将未选图片从记录中删除。首次导入后沿用原目标并保留重试去重状态。
- 左侧只有一份搜索表单：三模式共用 `brief/sources/keywords/ai-mode/limit/batch-count` 与 Eagle 目标；右侧只展示结果。实时搜索描述限 200 字，原始草稿保留；文字模式显式选择整理参考集才走 `/api/jobs`，保留 5,000 字需求、来源链接、Cookie、分类与自动入库。结果导航不改变搜索行为。上传前保存输入快照，异步返回不覆盖后来清空的查询，粘贴取决于左侧图片模式而非右侧标签页。
- 网页统一文字搜索使用本地加权召回；严格 AND 文字接口继续供 HTTP/MCP 使用。花瓣与其他四个平台共用左侧图源选择，外部视觉 worker 复用既有花瓣浏览器搜索/下载链路。
- 前端搜索范围和图源存于 localStorage；搜索结果与上传 ID 不写入 localStorage。异步轮询须核对搜索 ID 与序号，清空或新搜索后旧响应不能覆盖当前状态。
- 来源失败不阻止其他来源完成；保留警告。图源限制与未实现功能按 README 如实展示。

## 自动批次契约（0.12.0）

`NewJob/VisualSearchRequest/VisualExternalRetry` 接受严格整数 `batch_count`（1–10）。新建默认 1，重搜省略保留原值；普通 `limit` 仍为每批 1–60。视觉 `limit` 保留 1–200：本地按原值召回一次，外部使用 `min(limit,60)`。精准候选预算每批为 `min(60, 每批目标 × candidate_multiplier)`，累计结果目标由 `result_limit` 表示。任务只规划一次，URL/内容跨批去重，仅新图进入复核；作者/作品限制和人工反馈在累计选择时生效。

同一 job 保存全部批次。公开 `batch_count/result_limit/batches`，其中 `batches` 为 `current/completed/total/stop_reason/history`；历史项为 `index/status/saved/duplicates/accepted/pending`，后两项可为当时累计快照。终止原因固定为 `completed/sources_exhausted/no_new_results/model_error/failed/cancelled`，进行中为空。视觉 envelope 的 `external.batches` 来自关联 job。批间不得短暂发布整个任务完成，后批失败仍返回既有成果。

`settings['continuation']` 是同一搜索私有的每来源可变状态，用于已验证分页及未消费候选；不能写入公开 job/MCP。来源耗尽、拒绝、限流或无可靠后页接口时停止该来源，不重复第一页或重启已停止来源。续搜沿用原关键词、指定范围和原有请求/响应/时间预算；图源模拟验证与真实下载验证分别记录。

普通 job 取消与 `POST /api/visual-searches/{id}/cancel` 都可在排队、规划、下载、复核阶段设置意图。`cancel_requested` 是布尔取消意图，执行阶段状态保持原值；前端/CLI/MCP 继续等待 `cancelled`；每个新的外部或模型操作前检查取消，当前有界请求允许等待结束。保留已有结果，取消/failed 不发起自动 Eagle 导入；正常/partial 仅在本轮结束后统一导入通过筛选的图片。清空前端后，旧响应仍须经过搜索 ID/序号保护。

CLI 三类搜索使用 `--batch-count`，`visual-cancel` 使用固定 HTTP 路由，`--wait` 在请求取消后继续轮询。MCP 创建/重搜参数在工具 schema 和直接客户端两层检查严格整数；`cancel_visual_search` 标注可修改、幂等且仅本机。批次响应使用精确白名单，未知终止原因/历史状态不透传；外部与 review 各最多 600 项，本地最多 200。`get_job/get_eagle_collection` 每页最多 60、`list_jobs` 最多 50 的只读分页保持原义。

接口专项：`.venv/bin/python -m pytest -q tests/test_reference_cli.py tests/test_reference_mcp.py`。完整回归明确指定 `tests`，避免搜入 `data` 内历史证据源码；不为验证接口发起真实模型请求或写 Eagle。

## Eagle 兼容说明

优先使用 Eagle 本机 API 完成文件夹、导入和收藏操作。部分旧版 API 会忽略空描述和 0 星级；工作台在读回确认清除未生效时尝试 V2 API。

只对已验证的 Eagle **4.0.0 / build 20240821**，V2 不可用时允许两个固定本机脚本模板：清空选定文件夹描述、取消选定图片收藏。模板校验素材库和目标，并通过 Eagle 原生保存后读回确认；没有接收任意脚本的工作台接口，也不直接写素材库数据库。其他旧版提示在 Eagle 中操作或更新，不应放宽版本保护来假定兼容。

## 本机状态与发布

`config/ai.json` 为运行配置；可保存本机密钥，或通过 `key_file/key_env` 引用已有密钥来源。`REFERENCE_HUB_CONFIG` 可指向已有配置文件，`REFERENCE_HUB_DATA` 可指向已有任务目录。`data/` 包含任务、下载图片和 Eagle 同步状态，`exports/` 用于导出。它们均不得提交到仓库。原安装脚本只准备依赖，启动器可复用服务或启动前台；`local_service.py install` 才注册 macOS 用户级常驻服务。

查询图存于 `data/reference-images/<image_id>/`，只接收本机 multipart 文件，不接受远程 URL 或 JSON base64。文件最大 20 MB、6400 万像素，EXIF 方向归一后清除元数据保存 PNG；裁剪每次创建独立文件，避免并发覆盖。上传有效期为 1 小时，读取时校验有效期，上传/读取触发清理；没有准点删除的后台定时器。视觉结果 envelope 为 1 小时内有效的内存缓存，服务重启后失效，外部普通 job 的图片和收藏保留。API/Codex 图片输入先转成私有临时 JPEG：API 发送 data URL，Codex 使用 `--image`，临时附件随调用结束删除。纯本地搜索不发送查询图或候选给模型。

MCP 依赖独立固定在 `requirements-mcp.txt`。桥接只接受本机 loopback URL，不跟随重定向，不经过系统代理，也不导入 app 或读取模型配置；只提供选定工作台工具。MCP 返回异步任务 ID，调用方需轮询。新增工具时维护调用说明和工具 annotations，不能把创建任务标为只读。

公开文档不要附个人绝对路径、实际素材库 ID、接口账号信息、运行日志或采集原图。增加配置字段时同步公开响应脱敏、前端行为和配置样例。

## 验证与后续方向

```bash
./.venv/bin/python -m pip install -r requirements-dev.txt
./.venv/bin/python -m pytest tests -q
```

测试使用模拟服务；确认 UI 修改还需查看桌面和手机宽度、浏览器错误、实际交互及失败提示。模型目录、设置保存和浏览合集可以独立验收；真实图源、模型推理或 Eagle 写入测试，应按本次请求范围决定并记录实际结果，不能沿用其他用户的授权。

尚未实现：Pinterest 账号整库，微博等其他图源，已有 Eagle 文件夹移动、图片多合集归属、自选文件夹封面。花瓣处于实验支持。X 无指定帖子链接时通过 FxTwitter `/2/search` 自动搜索，最多 3 个词；传入帖子链接时只导入指定帖子。搜索结果 `results[].media.photos` 保留实际帖子来源，过滤非照片和转发；搜索错误保留已找到图片并显示警告。小红书采集器已移除；新建任务不再接受该来源或链接。历史任务与 Eagle 图片仍保留原始来源标记，读取和导出不依赖当前可选图源。

视觉搜索落地顺序：当前完成第一阶段 Pillow 本地闭环和第二阶段模型关键词增强；第三阶段计划采用后台增量 SQLite 索引，允许边建边搜、暂停/继续/重建，明确 2,000 条以上的真实覆盖并对少量候选模型重排，再评估 CLIP。多图组合已实现；搜索历史、OCR、相似图与 Eagle 标签联合过滤均未实现，不引入重型 embedding 依赖来替代本地优先的行为。

链接采集器通过独立 `settings["warnings"]` 报告逐链接失败；成功候选继续下载，有候选且有警告时图源状态为 `partial`。多图源并发不能共用这个列表。测试覆盖有效图片、来源、限制、错误页面、去重和保留其他成功链接；真实验证仍需分别记录候选与实际文件下载，不能仅凭 HTTP 200 或状态脚本存在认定采集成功。

Behance 关键词采集使用匿名公开 `/v3/graphql`：`search(type: PROJECT)` 获取经过ID/作品URL一致性校验的作品，`project(id)` 的 `allModules` 只读取 `ImageModule.imageSizes`。`size_original` 优先，其次 `size_max_3840/size_fs`，遵守下载像素限制。详情读取失败时封面标注；请求级错误/403/429/超时停止后续网络请求并保留已有结果。最多3词、30作品/词、每作品最多6图及来源总时间上限。指定作品链接保持原gallery-dl路线，不与关键词搜索混合。

Behance 图片下载遇到本机污染的 `2001::/32` DNS回答时，公网校验可对固定2个CDN且HTTPS执行窄回退：每次检查既有loopback系统HTTP代理和bypass，Cloudflare DoH复核A/AAAA全部global，限制32KB与统一12秒截止/单请求6秒。仅DNS复核按分钟缓存4项并按代理区分；动态代理门禁不缓存。LAN、loopback、链路本地、其他保留IP、其他域名不回退，重定向每跳重新校验。此路线依赖现有本机代理和公共DNS可达，不修改系统代理/DNS设置。

图源失败处理：FxTwitter 的完整搜索404空结果JSON按无结果处理，继续最多3个关键词；HTML404、异常结构、403/429、期限和大小限制仍停止。部分成功时保留空时间线警告。设置 `HUABAN_BROWSER_CDP_PORT` 时，花瓣搜索与下载必须通过 `huaban_browser.py`；桥不可用时直接记录来源失败，不回退后台 HTTP。搜索使用浏览器会话，图片以 `credentials: omit` 获取固定白名单 CDN 内容；每次操作创建自己的隐藏后台页面，结束后只关闭该页，不操作已有标签页。浏览器级 WebSocket 发送 `Target.createTarget(url, background:true, hidden:true)`，并保持创建会话直到操作结束。先检查 `/json/protocol` 的实际参数，防止旧浏览器忽略 hidden；不支持时 `background_unavailable` 早停，不回退 `/json/new`。正常 `Target.closeTarget` 与断开 owner 会话双重清理；页面调试端点仅使用固定本机端口。没有配置浏览器桥时，旧后台下载遇 HTTP567 仍按 CDN 防护拦截报告并停止同一图片主机的后续花瓣请求。所有路径保留其他来源与已取得结果，来源状态包含实际下载成功和失败数。

花瓣桥返回固定错误信封，只投影受控错误码和整数 HTTP 状态，不保留页面正文。采集器逐词积累，够数早停，后词失败保留已有候选；每次操作最多 20 秒，来源共享原 deadline，timeout/network_error 且无 HTTP 状态才允许一次全来源重试。下载 fatal 首错即停，timeout/network_error 连续同类两次早停，成功重置；计数包含 `download_failed` 与 `browser_skipped`，失败花瓣候选不消耗其他来源的共享 URL。媒体 HTTP401/403 不能直接证明登录失效。每次操作之外保留最多 2 秒关闭自建标签页的清理预算；不承诺超时或取消立即返回。工作台渲染 `job.warnings`，面向用户的具体原因须同步到该字段。

## Pixiv 采集约定

`pixiv_collector.py` 使用实测网页 AJAX，只读取返回的原图或明确标记的预览，不猜 URL。严格解析作品/作者及语言前缀，作者分区保持范围；详情核对作品与作者 ID，忽略头像、广告、小说和动图。最多3词×3页、40请求、单响应2MiB，沿用共享 deadline/cancel；全局访问错误早停，单作品404可继续。CDN HTTP401/403/429/5xx 与网络错误停止后续 Pixiv 下载，记录 download_succeeded/download_duplicates/download_failed/download_skipped，保留其他来源。

Cookie 仅本机 Netscape 文件，筛选 pixiv.net 域，0过期值按会话Cookie处理，其他过期Cookie不发送；不持久化至任务、公共搜索响应、模型或CDN。支持普通/视觉/重搜HTTP、CLI、MCP。

下载每跳调用 `check_pixiv_media_url`，必须为 HTTPS 固定官方 CDN、完整年月日时分秒资产路径、相同作品和图片页。固定CDN的198.18/15假IP只在当前loopback HTTPS代理可用且未bypass时，经Cloudflare A/AAAA全部global验证后返回代理，下载显式走该代理；其他私网/保留地址继续拒绝。共享DNS缓存按主机/分钟/代理，门禁不缓存。Behance原有Teredo回退条件保持。

## 显式人工选择入库

搜集记录 `export-button` 现在按 `filteredItems()` 提交 `/api/jobs/{id}/eagle/selection`，包含明确ID和 `confirm_selection:true`。该单独路径可防止页面先更新、旧服务忽略新增字段时扩大导入范围。API先校验全部ID与目标，再持久化所选项的人工like，保持模型评审和未选图片；旧默认入库仍只接受accepted。worker只接收本次ID，manifest不裁剪，state沿用既有SHA核验、同步目标和不重复提交规则。首次手动同步的名称沿用原任务名称，已有同步则按原绑定。支持多批次最多600条显式ID。
