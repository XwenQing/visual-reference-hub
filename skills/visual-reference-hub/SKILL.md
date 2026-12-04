---
name: visual-reference-hub
description: 根据文字、查询图片或图文组合检索 Eagle 相似素材和跨平台参考图，通过模型 API 或本机 Codex 生成搜索词、看图分类、去重并保存来源，精选后追加到 Eagle 项目合集与主题子合集，或导出离线参考图板。适合包装、海报、电商视觉、摄影与概念场景参考搜集。
---

# 参考图工作台

先定位包含 `reference_cli.py` 和 `app.py` 的仓库根目录。skill 保留在仓库中时，根目录是本 skill 目录的上两级；独立复制安装后使用用户提供的仓库位置。使用仓库的 `.venv/bin/python`，配置和完整操作说明见仓库 `README.md`。不要继承其他用户的接口或运行数据。

## 一键自动引导平台登录与环境体检

全平台登录要求、会话有效期（含 Pixiv / 微博 / 小红书 / 花瓣 / 抖音及官方 `douyin-open-cli` 边界）与完整步骤已单独整理在配套技能 **`skills/visual-reference-hub-auth/SKILL.md`**（`visual-reference-hub-auth`），引导登录时请优先按该技能执行。

用户粘贴工作台 `codex_auto_login_prompt` 或要求自动引导登录时，使用本机 MCP；不要直接打开凭据文件或导出浏览器 Cookie。

1. `get_setup_verify()` → `get_platform_status(refresh=true)`，先报告环境阻塞项。
2. 用户选择小红书时 `get_xhs_service_status()`；未安装用 `manage_xhs_service(action="install")`，每 2–5 秒查询同一服务状态，直到 `ready` / `failed`。安装后 `manage_xhs_service(action="start")`，继续查状态。首次浏览器下载约 181 MB，向用户说明阶段和实际字节进度；失败不循环重装。不启动用户未选择的平台。
3. 对未登录的 Pixiv / 微博调用 `start_platform_login(platform="pixiv" / "weibo")`；用户本人在专用窗口或工作台扫码，再每 2–5 秒 `poll_platform_login(platform=...)`。二维码过期时显式 `start_platform_login(platform="weibo", refresh=true)`。等待约两分钟仍未完成时报告待用户操作，后续继续查询，不反复打开窗口。小红书扫码需用户在本机服务支持的界面完成，服务启动不等于登录成功。
4. `run_download_preflight(platforms=[用户所选平台])`；分别报告安装、服务在线、会话状态和下载链路。会话过期或平台验证时需重新登录，保存状态不代表当次采集已通过验证。该流程不创建搜图任务、不写 Eagle、不新增定时任务。

这些工具只访问本机 HTTP 接口；MCP 状态输出不包含 Cookie、令牌、私有路径或原始服务日志。登录二维码请在工作台查看。服务安装只写应用数据目录，支持 Windows/macOS amd64/arm64，不安装系统常驻项。工作台重启后不凭旧 PID 停止未知进程。

## 视觉搜索流程

用户提供查询图片或要求找相似图时，优先使用视觉搜索，让工作台负责探索、Eagle 保存精选。CLI 视觉命令需连接运行中的本机服务（默认 `http://127.0.0.1:8766`，可用 `--url` / `REFERENCE_HUB_URL` 指定）；普通 `run` 仍无需常驻服务。先用状态接口确认服务与当前 Eagle 库，不为配置验证新建模型图片任务。

- 只填 `text` 是文字搜索；单图用 `image_id/crop`，多图用 `images:[{image_id,crop?,role?,focus?}]`（1–4 张，与旧字段互斥），加 `text` 为图文搜索。网页图文模式每添加一张自动增加下一参考位，固定卡片高度，支持多选、拖拽、粘贴及逐图裁剪。CLI 重复 `--image` 添加多图，`--crop` 仅用于单图；MCP 逐张上传真实本机图片后传 `images`。裁剪 `x/y/width/height` 使用原图 0–1 比例。
- 先搜索 `targets=["eagle"]`，使用 Pillow dHash、颜色直方图和画幅比例召回，标题、标签、备注、分类和合集路径文字命中增加排序权重；该操作不调用模型。
- 用户需要外部结果时加入 `external`，明确选择 `api` 或 `codex`，不在失败后静默切换。模型综合正向参考图与文字约束生成中英文组合词，复用 Pinterest、花瓣、ArtStation、Behance、X 采集器；这不是 Lens 或平台原生反向图片搜索。
- 只创建一次查询，轮询同一 `search_id`。外部失败保留本地结果；补文字后重试模型，或编辑 `keywords` 直接重新采集。先核对实际下载文件与警告，再挑选精选图片导入 Eagle。查询不自动导入，本地结果已经在 Eagle，无需重复写入。

CLI 示例（通过参数传固定路径和用户内容，不把原始文字拼接为 shell 代码）：

```bash
./.venv/bin/python reference_cli.py visual-search --image /absolute/path/reference.png --target eagle
./.venv/bin/python reference_cli.py visual-search --image /absolute/path/reference.png --text '复古咖啡包装' --target eagle --target external --ai api --wait
./.venv/bin/python reference_cli.py visual-show SEARCH_ID
./.venv/bin/python reference_cli.py visual-search --text '复古咖啡包装' --target external --ai none --limit 24 --batch-count 3 --wait
./.venv/bin/python reference_cli.py visual-retry SEARCH_ID --keyword 'retro coffee packaging' --wait
./.venv/bin/python reference_cli.py visual-cancel SEARCH_ID --wait
./.venv/bin/python reference_cli.py import-visual-eagle SEARCH_ID --result-id RESULT_ID --folder-id FOLDER_ID --library-key LIBRARY_KEY
```

MCP 顺序为 `upload_reference_image(local_path)` → `visual_search_references(image_id 或 images, text, targets, sources, ai_mode, library_key)` → `get_visual_search(search_id)`；编辑词/补文字用 `retry_visual_external`，选择导入用 `import_visual_to_eagle`。HTTP 顺序为 multipart `POST /api/reference-images` → `POST /api/visual-searches` → `GET /api/visual-searches/{id}`，重搜和导入分别为 `/{id}/external` 与 `/{id}/import-eagle`。导入使用当前外部结果原始 ID 和 `folder_id/subfolder_id/folder_name/library_key`，不提交任意图片或本地结果 ID。

上传最大 20 MB、6400 万像素，EXIF 元数据清除，`image_id` 有效期 1 小时；后续上传/读取清理过期图片，服务重启会丢失内存搜索 envelope，外部 job 图片仍保留。API/Codex 外部增强会把查询图或裁剪图与文字交给所选服务，使用相应用量；仅 Eagle 搜索不发送查询图或本地候选给模型，不创建公开图片 URL。

当前最多检查 2,000 条 Eagle 记录。报告图片模式实际 `visual_count` 或文字模式 `candidate_count`；说明 `skipped_count` 原图不可用和 `truncated` 尚未覆盖全库，不能把 `scanned_count` 当作成功视觉覆盖。SQLite 增量索引、暂停/继续/重建、扩大覆盖、本地模型重排和 CLIP 尚未实现；外部候选精准复核已实现，多图组合已实现并按所有参考图相似度均值融合；搜索历史、OCR、相似图与 Eagle 标签过滤为后续功能，不得声称已实现。

图片比较采用约 20 秒预算，达到预算时返回已取得的结果和 `unprocessed_count` 尚待比较数；它与已处理但不可用的 `skipped_count` 不同。再次搜索会复用特征缓存。`thumbnail_count/original_count` 说明成功提取特征所用的缩略图与原图数量，不能声称已有后台持久索引。

## 自动批次与停止（0.12.0）

普通与视觉搜索可传严格整数 `batch_count:1..10`，新建默认1；CLI `run/visual-search/visual-retry` 对应 `--batch-count`，重搜省略保留原值。普通 `limit` 是每批1–60；视觉 `limit` 保留1–200供本地一次召回，外部每批 `min(limit,60)`。每批结果累计到同一job，规划只做一次，去重后的新图才送模型，作者/作品限制作用于全部累计结果。精准候选每批最多 `min(60, 每批目标 × candidate_multiplier)`，最终匹配上限为每批目标乘批次数；下载候选不代表风格命中。

仅按采集路线已验证的页码、游标和未消费候选继续；读完、无新增或访问受限提前停止。没有可靠续搜接口的来源（包括当前X搜索）消费现有候选后结束，不重复第一页、换词或扩大用户指定范围凑数。不得承诺任意平台连续取到600张，也不能把模拟分页测试说成真实线上可用。

停止视觉搜索用 MCP `cancel_visual_search(search_id)`、HTTP `POST /api/visual-searches/{id}/cancel` 或 CLI `visual-cancel SEARCH_ID --wait`；普通任务用 `cancel_job` 或 `POST /api/jobs/{id}/cancel`。`cancel_requested:true` 表示已收到停止请求，阶段状态仍可为进行中，继续轮询至 `cancelled`；当前有界请求可能需要等其结束。停止不创建新任务，保留已下载/已复核结果，取消不自动写Eagle。普通任务仅在本轮正常或partial结束后统一导入通过项；视觉仍精选后入库。

报告 job 的 `batch_count/result_limit/batches` 或视觉 `external.batches`，分清当前批、已完成批、累计保存与匹配数及提前终止原因；某批完成不等于整轮完成。只读 `get_job/get_eagle_collection` 的limit仍是最多60的分页，与批次数无关。采集游标、Cookie与私有文件路径不进入公开结果或交接。

## 精准筛选与作者发现（0.9.0）

用户要求按风格精筛时，在视觉搜索或普通任务传 `precision:{enabled:true,focus:["layout","color"],must_have:"…",exclude:"…",min_score:70,max_per_author:4,max_per_project:2,candidate_multiplier:2}`。需要已选API或Codex，不支持none。每个搜索批次候选最多60张；每次模型复核同时看正反参考与候选，不只把查询图翻译为关键词。API旧请求默认不启用；网页外部模型搜索默认启用。只搜Eagle时不启用精筛。

查询图role为positive/negative，focus写清参考或排除的方面；最多4张。负例不进入本地正向匹配。模型分数不是准确率，硬约束违反时拒绝，不确定/失败未复核时pending。读取external_results（匹配）、review_results（待确认/已排除）和precision计数；不能将下载候选数说成风格命中数。Eagle仅导入accepted项，普通搜集原图与排除原因仍保留。

POST `/api/visual-searches/{id}/feedback` 提交result_id/vote/reason，vote为like/dislike/none。喜欢为人工确认，可覆盖模型与作者/项目上限；不喜欢排除；none撤销。当前search重搜会带上最多8张正反参考（原图优先）及反馈原因，并保留相同图片的人工决定；不是跨项目长期偏好模型。服务重启或1小时后需重新查询，job反馈仍保留。

来源能力由GET `/api/source-capabilities`返回。ArtStation作者可选discover_following:true，max_following_authors默认3、最多10，仅一层，每作者最多抽样6张；其他平台关注暂不支持。保留seed_url、原作source_url及作者/收藏者区分，不把关注关系当作质量证据。已真实读取一个ArtStation作者的作品元数据；Behance样本受403限制，Pinterest画板与关注仅模拟验证，运行时仍需逐来源核对实际结果。

## Pixiv（0.11.0）

工作台与 CLI/MCP 图源 ID 为 `pixiv`，可按关键词或 `source_urls` 中的 Pixiv 作品/作者链接采集。作品用 `/artworks/ID`，作者用 `/users/ID`；`/illustrations`、`/manga` 分区保留范围。多图按图片限额读取原图；仅有预览时标题会标注，动图/小说/书签/关注扩展不支持。受限时可传 `pixiv_cookies` 本机 Netscape 文件路径，CLI 对应 `--pixiv-cookies`，也支持服务环境 `PIXIV_COOKIES`；不要读取或在聊天输出 Cookie 内容。公开来源当前可匿名使用，运行时仍需分别核对实际候选与文件。失败会保留已有结果并提示，其他来源继续。

## 搜集流程

保留用户的需求、排除项和参考用途，使用同一完整 brief。每批数量未指定时取24张、上限60，批次数未指定时取1。优先 Pinterest；场景、插画和概念设计可搭配 ArtStation。花瓣已接入专用 Chrome 浏览器关键词搜索与下载，默认不加入；用户选择时先确认工作台 `huaban_browser.enabled/connected`，专用浏览器需保持打开，首次使用由用户登录。Behance 支持关键词搜作品图片，也可用指定作品链接导入。X（Twitter）支持关键词自动搜图，也可提供公开帖子链接指定导入。没有适配器的平台如实说明。

Eagle 导入、新建合集、编辑与收藏会写入用户的实际素材库。按用户本次要求和已有授权设置 `eagle_import`，不能继承示例或其他用户的授权；仅需搜集或导出时明确设为 `false`，因为 CLI 和请求模型默认导入。

把请求通过文件工具写成临时 UTF-8 JSON，再运行仓库内的 `reference_cli.py run --request-file <文件路径>`。不要把原始需求拼成 shell 代码。下例用于用户已要求存入 Eagle 的任务：

```json
{"brief":"咖啡品牌包装和海报，复古配色、大字号排版，排除人物照片","sources":["pinterest"],"limit":24,"ai_mode":"api","eagle_import":true,"eagle_folder_name":"参考图_咖啡品牌"}
```

`keywords` 可追加中英搜索词；`source_urls` 支持 Behance 作品/作者、ArtStation 作品/作者、Pinterest Pin/画板、X/Twitter 公开帖子、小红书笔记/分享链接和抖音作品/分享链接（例如 `https://x.com/Designer/status/123456789`），并且必须同时在 `sources` 中选择对应来源。小红书完整笔记链接必须保留 `xsec_token`。Behance、X、小红书和抖音链接均可选，留空则自动搜索，填写某平台链接则该平台只采集指定来源，不因受限回退全站搜索。每次最多 10 个链接。`ai_mode: api` 使用用户已配置的模型接口；用户选择本机时用 `codex`，使用当前 ChatGPT 登录和默认模型的共享用量。跳过 AI 时选 `none`。模型模式不能在失败后静默切换。尚未配置模型时先完成配置，不为验证配置创建重复的收费图片任务。

项目合集和主题子合集是 Eagle 的真实文件夹。用户指定已有项目时先读取 `/api/eagle/collections`，按实际 ID 与当前 `library_key` 设置 `eagle_folder_id/eagle_library_key`；指定主题时增加 `eagle_subfolder_id`，整批归入该处。子合集留空时按 AI 分类复用或新建主题子合集。新项目用 `eagle_folder_name` 按项目命名。不指定名称或 ID 时工具兼容生成独立文件夹。同一记录再次导入沿用首次目标，不会重复提交或转移已有图片。Eagle 需打开并载入素材库。

工作台首页以合集封面、数量和子合集浏览 Eagle 当前图片，名称、描述和收藏写入 Eagle；搜集记录用于进度与离线导出。已有文件夹移动、图片多合集归属和自选 Eagle 封面未实现，不得声称完整复制 Cosmos 的所有功能。不要为展示新管理方式重新触发付费模型任务；先使用已有 Eagle 图片验收。

命令可能耗时数分钟。等待运行完成，适时查看 `data/<参考集ID>/job.json` 的阶段，不为状态查询重复创建任务。前台网页也会显示任务进度。

完成后读任务 JSON，检查来源结果、警告、图片实际数量、`analysis_status` 与 `eagle` 入库确认。按任务挑选代表图片，通过 `view_image` 检查。不能把需求拆解、候选 URL、文件下载、模型配置齐全或提交 Eagle API 的 success 当作实际分类或入库完成。

需要离线包时运行 `reference_cli.py export <参考集ID> --out <绝对路径.zip>`，导出分类图片、来源清单和离线 `index.html`。返回实际结果、Eagle 目标或导出文件，明确任何未完成部分。网页使用 `启动参考图工作台.command`，或显示正在运行的本机工作台 URL。

也可通过现有网页服务的 `POST /api/jobs` 执行相同 JSON 请求，`GET /api/jobs/<id>` 查询阶段；`POST /api/jobs/<id>/eagle` 导入已有参考集。或使用 `reference_cli.py import-eagle <id> --folder-name <名称>`，无需常驻服务。详细接口见项目 README。

模型配置位于本机被忽略的 `config/ai.json`，可引用已有密钥文件或保存用户输入的本机密钥。不要将密钥值写入请求文件、任务、提示或输出；查看设置使用不含密钥的 `/api/settings/ai`。`GET /api/settings/ai/models` 根据已保存接口获取模型列表，不运行推理；网页支持下拉选择和手动填写，选择后保存才生效。更换接口需提供该接口密钥，不自动转发旧密钥。模型列表不代表支持图片输入。更换提供方或密钥时尊重用户选择，不能为测试反复新建图片任务。

## 采集边界

Pinterest 支持关键词、指定Pin和画板；作者/画板提取为公开匿名路线，不使用关键词搜索的Cookie文件。ArtStation 详情受限时可能只有作品封面，标题会标记。Behance 关键词搜索、指定作品链接及 X 关键词搜索和公开帖子图片导入为实验支持。Behance 最多尝试3个关键词；只采作品图片模块，详情受限时标题标注作品封面。X 无帖子链接时按需求自动搜索（最多 3 个关键词）；也接受 `x.com` / `twitter.com` 的 `/status/<数字>` 或 `/i/web/status/<数字>` 链接，仅导入指定帖子；`/photo`、搜索页、用户页和视频会被拒绝或跳过。自动搜索得到候选不等于图片实际下载成功，分别核对来源和文件。一个图源失败后允许其他图源完成，不持续重复撞失败来源。

小红书通过工作台管理或用户单独启动的本机采集服务接入；抖音通过用户单独启动的本机采集服务接入：小红书使用 `xiaohongshu-mcp` 的 `/api/v1/feeds/search`、`/api/v1/feeds/detail`，抖音使用 TikTokDownloader 的 `/douyin/search/general`、`/douyin/detail`。两者均需登录或令牌，服务未连接时任务会明确失败。小红书只读取图文笔记图片；抖音只读取图集图片，视频作品只保留封面，不请求或下载视频地址。图片 URL 只接受对应平台 CDN，短链只跟随官方分享域名；不会读取日常浏览器 Cookie，也不会回退未授权网页抓取。没有可靠跨批游标时消费当前候选后停止。X 多链接失败时保留其他成功图片，检查逐来源警告。

匿名 Pinterest 采集先行。需要登录时告知用户当前限制；工具不会自动导出浏览器 Cookie。仅在用户主动提供路径时传入 `pinterest_cookies`。不要将 Cookie、私密登录页内容写入需求、交接或模型输入。

X 搜索404空结果可能是无匹配或上游搜索时间线不可用，继续尝试有限关键词不代表恢复；当次所有词均无结果时如实报告。花瓣任务优先通过已启用 `HUABAN_BROWSER_CDP_PORT=9335` 的工作台 `POST /api/jobs` 执行搜索、下载及 Eagle 导入；普通 CLI 直跑也必须启用同一环境并使用当前源码。专用 Chrome 通过浏览器搜索和当前 `huabanimg.com` CDN 下载，不读取或导出日常 Chrome Cookie。连接、超时、登录或下载失败时如实报告，不回退普通 HTTP；未启用桥时仍可能 HTTP567，不反复撞受限主机。

花瓣逐词保留候选，后词失败不丢前面结果；整个来源只允许一次无 HTTP 状态的 timeout/network_error 重试，共用总预算。下载断开、访问拒绝、限流、CDN 拦截首次停止，连续两次同类超时或网络失败也停止。使用工作台具体 warning/error_code 诊断，不把 CDN 的401/403确定说成账号未登录。继续其他已选来源，不擅自加平台；仅选花瓣时如实说明缺额。人工扩展下载→解压→Eagle导入可作备选，但仍受平台限制，不能称为工作台已实现 ZIP 上传或自动绕过拦截。

花瓣搜索与下载使用专用 Chrome 的隐藏后台页面，共享专用登录态但不出现在标签栏、不切换页面或激活窗口。窗口可最小化，需保持浏览器进程运行；登录和验证由用户在可见专用窗口处理。协议不支持后台隐藏页面时显示 `background_unavailable` 并停止，不回退可见页面。

图片保留来源用于参考。不要声称采集图片自带商用授权，不要生成伪造来源、分类或下载数量。
