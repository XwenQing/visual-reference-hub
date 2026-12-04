# 参考图工作台 · Visual Reference Hub (`v0.20.1`)

## 独立离线安装包 `.exe` / `.dmg`（免 Python/PyPI，国内首选）

直接在 [GitHub Releases](https://github.com/XwenQing/visual-reference-hub/releases) 下载 Windows `ReferenceDesk-<版本>-windows-x64-setup.exe` 或 macOS `ReferenceDesk-<版本>-macos-arm64.dmg` / `macos-x64.dmg`。安装包自带运行环境；下载后安装与启动无需访问 PyPI，平台采集仍需网络。

**极速测速引导器一行命令**（引导器本身需要联网，测速直连与镜像，显示下载进度，严格校验 SHA-256 后才安装）：

Windows PowerShell：

```powershell
irm https://raw.githubusercontent.com/XwenQing/visual-reference-hub/main/scripts/bootstrap.ps1 | iex
```

macOS 终端：

```bash
curl -fsSL https://raw.githubusercontent.com/XwenQing/visual-reference-hub/main/scripts/bootstrap.sh | bash
```

已下载源码也可双击 `极速一键安装_Windows.bat` / `极速一键安装_macOS.command`。`REFERENCE_HUB_MIRRORS` 可用逗号分隔的 HTTPS 镜像域名前缀覆盖默认镜像（`https://ghfast.top/`、`https://gh-proxy.com/`）；直连始终参与测速。原始引导脚本首次下载仍需能访问 `raw.githubusercontent.com`，受阻时请手动下载 Releases 安装包或在源码中运行引导器。镜像会接收公开下载请求；校验文件和安装包来自同一发布，SHA-256 用于一致性检查，请选择你信任的线路。缺失校验记录、重复记录或校验失败均中止安装。

安装后会尝试注册已安装的 Codex MCP，并打开 `http://127.0.0.1:8766/`；没有 Codex 时显示可复制的接入命令。引导器不安装 Codex，不自动启用每日采集。macOS 拷贝到 `/Applications` 需要相应目录权限；权限、签名或系统提示请本人按系统流程处理。Windows 使用当前用户安装目录，执行 `/S` 静默安装。

[如果对你有帮助，欢迎点击项目右上角 **Star** 收藏支持](https://github.com/XwenQing/visual-reference-hub)（如果对你有帮助，欢迎前往 GitHub 点 Star 收藏支持本项目）。

描述设计需求，自动拆成中英搜索词，跨平台搜集参考图，下载去重，再用视觉模型生成分类、标签、配色、相关性评分和参考理由。结果可以导入 Eagle，以项目合集和主题子合集管理，内置 **画师日更自动巡检、微博扫码/Pixiv 持久化登录、专业看图灯箱与自进化观测台**。

工作台包含本机网页、HTTP API、命令行、MCP 和配套 Codex Skill，**完整支持 Windows 10/11 与 macOS 13+**。模型配置和采集数据保存在自己的电脑上，仓库不包含密钥、Cookie 或采集图片。

## 桌面安装版（macOS / Windows）

安装包内置 Python、网页、采集依赖和官方 MCP SDK，无需安装开发环境。前往 [GitHub Releases](https://github.com/XwenQing/visual-reference-hub/releases) 下载对应平台的 macOS DMG 或 Windows Setup EXE。双击后在系统浏览器打开工作台；页面顶部「新手 / Codex」和「MCP 接入」支持一键体检、复制 Codex MCP 命令和查看本机地址。

安装版配置和图片保存在用户资料目录，与源码版本分别保存。升级或卸载前停止采集并断开 MCP 连接；卸载保留用户资料。首次安装、签名提示、花瓣浏览器、退出方式及 MCP 接入见 [桌面安装说明](docs/DESKTOP_INSTALLATION.md)。构建入口为 `scripts/build_desktop.py`，产物和 SHA-256 在 `dist/`；各平台验证状态见 [验证记录](docs/DESKTOP_VERIFICATION.md)。

## 开发者源码安装与启动

需要 **Python 3.12 或更高版本**。当前实际验证环境为 macOS；`.command` 脚本供 macOS 使用。Eagle 功能需要安装并打开 [Eagle](https://eagle.cool/)，载入目标素材库。

在仓库根目录使用 [uv](https://docs.astral.sh/uv/)：

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
./.venv/bin/python launcher.py
```

也可以使用 Python 自带的环境工具：

```bash
python3.12 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
./.venv/bin/python launcher.py
```

macOS 上可依次双击「安装依赖.command」和「启动参考图工作台.command」。启动器会复用已运行的工作台，或在 `8766–8775` 中选择空闲端口并打开浏览器。保留终端窗口，按 Ctrl+C 停止服务。它不会安装开机常驻服务。

需要长期供本机 AI 软件调用时，可安装登录后自动启动的常驻服务，固定使用 `http://127.0.0.1:8766`，无需保持终端窗口。步骤见 [本机常驻部署](docs/LOCAL_DEPLOYMENT.md)；支持 MCP / 自定义 HTTP 工具的软件可按 [AI 调用说明](docs/AI_INTEGRATION.md) 接入。

固定端口启动：

```bash
./.venv/bin/python app.py --port 8766
```

打开终端显示的地址，默认是 <http://127.0.0.1:8766/>。服务只监听本机，不适合作为未经额外设计的公共服务器部署。

## 模型配置与第一次搜集

展开「配置模型 API」，填写自己的兼容接口地址和 API key。工作台会获取可用模型列表；选择模型、接口格式后点击「保存配置」。支持 **Chat Completions** 和 **Responses**。接口不提供模型列表时，可以手动填写模型名称。

获取列表不会执行模型推理，也不会自动保存选择；模型列表本身不能证明支持图片输入，请选择提供方确认支持看图的模型。「测试连接」会发送少量文本，因此只能验证文本连接；实际搜集时才会进行图片分析，并使用所选服务的额度。

同一接口留空密钥会沿用已有配置；更换接口需填写对应密钥。新密钥点击保存后才写入被 Git 忽略的 `config/ai.json`，不会回填到页面或进入导出包。手工配置格式见 [配置样例](examples/ai-config.example.json)，不要将真实密钥提交到 Git。没有本机配置文件时，也支持 `OPENAI_BASE_URL`、`OPENAI_MODEL`、`OPENAI_API_KEY` 环境变量。

「整理方式」还支持：

- **本机 Codex**：需要可用的 Codex CLI 和 ChatGPT 登录，使用其当前默认模型与共享用量。
- **仅搜集图片**：跳过模型调用，使用填写的搜索词采集。

例如输入：

> 年轻化国风中秋礼盒，重点看包装结构、柔和配色和留白版式，排除人物照片。搜集 24 张，按参考用途分类。

选择图源和数量，再确定是否导入 Eagle。AI 会接收需求和下载图片；各图源失败或分析未完成时，页面会显示具体提示，已有图片仍可浏览和导出。实际数量可能因限流、下载失败、去重而少于设定上限。

## 自动批次搜索（0.12.0）

「搜索批次数」默认 1，可设 1–10，完成一批后自动继续，已保存结果逐批合并到同一记录。普通任务的 `limit` 仍是每批目标数量（1–60）；视觉 API 的 `limit` 仍为 1–200，本地 Eagle 按原值只召回一次，外部每批使用 `min(limit,60)`。例如每批 24、3 批的外部结果目标上限为 72 张，实际结果受下载、去重和筛选影响。

精准筛选每批最多下载 `min(60, 每批目标 × candidate_multiplier)` 张候选，仅复核新增图片；累计匹配结果不超过每批目标乘批次数，每作者/每作品上限作用于全部批次。下载候选数不等于最终匹配数。模型规划只做一次，后续批次沿用原关键词、来源及指定作者/作品/画板范围。

来源仅按已验证的页码、游标或尚未消费的候选接续。读完、无新增、访问受限或模型失败时会提前结束；没有可靠续搜接口的路线（包括当前 X 搜索）消费已取得候选后停止，不重复第一页或换词凑数。10 批不代表任意平台都能连续取得 600 张。

可在搜索过程中停止，保留已下载和已复核结果。`cancel_requested:true` 表示已收到停止请求，阶段状态仍可为进行中，继续查询至 `cancelled` 才确认停止；正在执行的有界请求可能需要等其结束。普通任务在本轮正常或部分完成后统一自动导入通过筛选的图片，取消或失败时不自动导入；视觉搜索仍由用户选择图片入库。旧请求省略 `batch_count` 保持单批，字段必须是整数，不能传布尔值或小数。

## 视觉搜索

0.10.0 在「搜索描述／补充描述」右侧新增 **AI 优化想法**。先输入「纸箱和宠物」这样的想法，再选择本机 Codex 或已配置的中转／模型 API。优化只发送文字及当前搜索条件，不发送参考图；会使用所选服务用量。本机 Codex 复用当前 ChatGPT 登录及默认模型，这是独立临时会话，不读取画布中的聊天记录。

结果先展示可编辑的描述（最多200字）、中英文搜索词、建议平台、参考维度与必须满足／排除条件。模型推测的方向列为待确认假设；可以在「补充调整方向」中输入「只看猫咪」等要求继续优化。点击「应用到搜索条件」才替换对应字段，原参考图、裁剪和指定作者链接保留，随后自行开始搜索。优化模式与搜索的模型增强开关独立；仅搜索本地Eagle时，生成的平台和外部关键词暂不参与本地检索。

优化支持停止、失败重试和过期恢复，不创建采集记录、不导入Eagle。预览仅内存保留1小时，服务重启后需重新生成；最多保留50份，最多4个进行中／排队任务。已有模型API配置直接复用，无须重新填写密钥。 macOS后台Codex会沿用已配置的本机HTTP(S)系统代理；已有显式代理环境优先，不修改系统代理或Codex配置。

0.9.0 新增「指定作者与作品」和「精准筛选」。可只粘贴来源链接开始外部搜索；只提供链接时跳过没有图文输入的 Eagle 检索。图文模式最多 4 张参考图，每张可标为正例或反例，并注明「只参考排版」「避开金属质感」等用途；本地 Eagle 只使用正例。

网页在使用模型的外部搜索中默认开启精准筛选，每批先下载最多目标数量 2 倍、不超过 60 张候选，再让已选择的 API/Codex 同时看参考图和候选图。重点维度、必须满足、排除项、最低分、每作者/每作品上限都可调整。结果分为匹配、待确认、已排除；分数是模型判断，不是校准后的正确率。无法判断和未完成复核的图片保留待确认，不为凑数放宽条件。使用模型会消耗相应额度；关闭模型时不执行或声称风格复核，API/Codex 不会静默互换。

外部图卡支持喜欢、不喜欢、反馈原因及撤销，和收藏分别保存。喜欢是人工确认，可覆盖模型判断；不喜欢立即排除。点击「结合反馈重搜」会使用本次搜索的反馈原因与最多 8 张正反参考（含原查询图，优先保留原查询图），相同图片保留人工决定。反馈记录保存在 job 中，搜索上下文仍有 1 小时有效期并在服务重启时失效；目前不是跨项目的长期偏好模型。

启用精准筛选的普通搜集任务也使用相同规则，Eagle 自动导入及手动导入只接收匹配或人工确认图片。原始候选、评审结果和拒绝原因仍保存在搜集记录及导出包，不会删除原图；没有通过的图片时不写入 Eagle。默认每作者最多 4 张、每作品最多 2 张，人工喜欢可覆盖这两项限制。

HTTP 可在 `POST /api/jobs`、`POST /api/visual-searches` 传入 `precision:{enabled:true,focus:["layout","color"],must_have:"平面海报",exclude:"人物摄影",min_score:70,max_per_author:4,max_per_project:2,candidate_multiplier:2}`。旧 API 请求默认关闭精准筛选。视觉 `images` 每项新增 `role:"positive"|"negative"` 和 `focus`；`POST /api/visual-searches/{id}/feedback` 接受 `result_id/vote/reason`，vote 为 `like/dislike/none`。结果中的 `external_results` 是匹配项，`review_results` 是待确认及已排除项，`precision` 返回实际计数。

左侧是统一的搜索面板，选择「文字」「以图搜图」或「图文结合」，共用描述、补充搜索词、图源、模型方式、结果数量和 Eagle 保存目标。右侧「搜索结果」只展示、收藏和筛选结果。图片支持上传、拖拽、剪贴板粘贴和手动裁剪；图文模式可添加 1–4 张参考图并补充描述，文字模式需填写描述。每上传一张图，下面自动出现下一张参考位；卡片和上传位保持固定高度，每张可独立更换、移除和裁剪。支持一次多选、拖入多图或连续粘贴；以图搜图模式使用第一张，切回图文模式仍保留其他参考图。实时描述最多 200 字，超出时提示缩短，不会截断；网页支持 JPG、PNG、WEBP、GIF，上传上限 20 MB、6400 万像素。页面会记住上次选择的 Eagle / 外部搜索范围及图源。

文字模式展开「搜集与整理」并勾选「按需求整理成参考集」，可沿用完整搜集流程：最多 5,000 字的设计需求、来源链接、Pinterest 登录文件、AI 分类和可选自动导入 Eagle。其余搜索先在工作台探索，再选择精选外部图片导入。自动导入关闭时仍可配置 Eagle 目标合集。

Eagle 本地搜索不调用模型，使用 Pillow 的 dHash、颜色直方图和画幅比例召回；文字命中标题、标签、备注、分类或完整合集路径时增加排序权重。优先读取 Eagle 已有缩略图并在内存中缓存特征，缩略图不可用时回退原图。多图在同一次素材扫描中计算各参考图的相似度，再取均值；有文字时仍按 70% 视觉、30% 文字加权。结果中的相关度是本地特征排序分数。当前最多检查按创建时间倒序的 2,000 条素材记录，页面显示实际文字搜索或视觉特征覆盖的图片数，并提示原图不可用及未覆盖全库的情况。

首次视觉搜索需要读取素材计算特征，单次比较以约 20 秒为预算，到时返回已取得的结果和实际覆盖数。未比较的素材单独计数，可以再次搜索继续利用缓存扩大覆盖；没有把待比较素材计为无效图片。文字搜索不受此视觉计算预算影响。

Eagle 与外部结果分栏显示。本地结果的收藏直接写回 Eagle；外部收藏持久保存在本次搜集记录中，可查看来源、勾选精选图片后再导入 Eagle。本地结果已经位于 Eagle，无需重复导入。工作台用于实时探索和筛选，Eagle 用于保存精选结果。

勾选「外部平台」后，选择 Pinterest、花瓣、ArtStation、Behance 或 X。选择模型 API 或本机 Codex 时，模型综合正向参考图、参考用途与文字约束生成组合的中英文搜索词，再复用所选采集器搜图；花瓣沿用现有专用浏览器桥，需要保持浏览器打开。填写「补充搜索词」后直接按这些词搜索，不调用模型规划；启用精准筛选时仍会对候选图进行模型复核；「不使用模型」也可直接按文字搜图，纯图片外部搜索需提供搜索词或指定来源链接。生成的词可以编辑，点击「结合反馈重搜」重新采集与筛选；模型失败时保留 Eagle 结果，补充文字并重试即可。API 和 Codex 不会在失败后自动互相切换。这一流程属于关键词扩展搜索，没有接入 Google Lens 或平台原生反向图片搜索。

查询图片只在本机上传，转换成清除 EXIF 元数据的 PNG，得到有效期 1 小时的 `image_id`，不会创建公开图片 URL。过期图片不可继续用于搜索，后续上传或读取会清理过期临时文件。选择外部模型增强时，查询图（或裁剪图）和文字会发送给所选服务：API 使用临时 JPEG 的 data URL，Codex 通过私有临时附件看图，两者都使用相应额度。只选择 Eagle 时，查询图和本地候选不会发送给模型。外部下载图片与收藏仍按普通搜集记录保存在本机。

本地搜索与外部关键词增强已经提供，0.9.0 进一步实现外部候选模型复核与筛选。本地后台增量 SQLite 索引、边建边搜、暂停 / 继续 / 重建、2,000 条以上覆盖和本地候选模型重排尚未实现；CLIP embedding 待评估。多图组合搜索已加入图文模式；搜索历史、OCR 和「相似图 + Eagle 标签」联合过滤保留为后续功能。

## 一键导入 Eagle

搜集记录工具栏原「导出」按钮改为「一键导入 Eagle（数量）」。点击后导入当前显示的图片；开启「已收藏」时只导入当前筛选的收藏，来源、分类、标签和搜索条件同样生效。按钮显示本次数量，处理中暂时禁用，并显示 Eagle 确认结果；重复导入会核对已有记录，不重复添加已确认图片。

这次点击视为对所选图片的人工保留决定：即使模型超时、待确认或自动排除，也可以导入；原始模型评审、其他候选和收藏标记保留。无需重新爬图或重新请求模型。旧「导入匹配结果」和自动导入继续按原筛选规则执行。文件夹留空时沿用原任务的目标或合集名称，已同步过的任务继续使用绑定的素材库和合集。

HTTP 一键操作为 `POST /api/jobs/{id}/eagle/selection`，提交 `result_ids`（1–600个当前任务图片ID）与 `confirm_selection:true`，可携带原 Eagle 目标字段。原 `/eagle` 接口同样支持这两个可选字段；省略时保持原匹配导入行为。ZIP/JSON 导出接口仍保留供已有调用方使用。

## 图源范围

| 图源 | 当前支持范围 |
| --- | --- |
| Pinterest | 关键词搜图；新增指定 `pinterest.com` Pin 或画板链接，不支持短链与账号整库 |
| ArtStation | 英文关键词搜索；新增指定作者/作品，可选作者公开关注的一层扩展 |
| 花瓣 | 关键词搜图与指定 `huaban.com/boards/画板ID` 画板分页采集；使用专用 Chrome 浏览器桥搜索和下载 |
| Behance | 中英关键词搜作品图片（实验）；可指定作品链接或作者主页 |
| Pixiv | 关键词搜索、指定作品和作者；支持多图原图，保留作者与作品来源；跳过动图 |
| X（Twitter） | 实验关键词搜图；也可提供 `x.com/.../status/...` 或 `twitter.com/.../status/...` 链接，仅导入指定帖子图片 |
| 小红书 | 通过本机 `xiaohongshu-mcp` 搜索图文笔记和读取指定笔记图片；需要先启动服务并登录，指定笔记需带 `xsec_token` |
| 抖音 | 通过本机 `TikTokDownloader` API 搜索图集和视频封面；只保存图片，不下载视频；需要先启动 API 服务 |

普通搜索默认选择 Pinterest 和 ArtStation；画师日更已接入微博（需扫码登录）及本机小红书服务。ShotDeck、新片场暂未接入。Behance、ArtStation 和 Pinterest 指定作者/画板使用公开匿名提取器，不读取浏览器 Cookie 或 gallery-dl 用户配置，Pinterest 画板路线暂不沿用关键词路线的 Cookie 文件。每次最多 10 个来源链接，需同时选择对应图源；某平台有指定链接时仅从这些来源采集，失败不会改成该平台全站搜索。关注扩展仅 ArtStation 作者支持，`discover_following` 默认 false，`max_following_authors` 默认 3、上限 10，固定一层，每个作者最多抽样 6 张，仍需独立风格筛选。其他平台关注、Pinterest 账号整库、Behance Moodboard 和 X 作者时间线尚未接入。`GET /api/source-capabilities` 返回支持范围。所有来源均受访问状态和限流影响；当前匿名实测 ArtStation `jama` 作者取得作品元数据，Behance 样本返回 403；Pinterest 画板与关注扩展只完成模拟回归，不能据此承诺实时可采。

Pixiv 可在左侧直接勾选，按关键词搜图，或在「指定作者与作品」粘贴 `https://www.pixiv.net/artworks/作品ID`、`https://www.pixiv.net/users/作者ID`。支持语言前缀；作者 `/illustrations` 和 `/manga` 分区会保持原范围，作者根页采集插画和漫画。指定来源不会回退全站搜索。多图按图片数量限额，使用接口实际返回的原图地址，不从缩略图猜原图；仅有可用预览时标题标注「预览图」。搜索使用普通标签匹配和安全模式，不使用会员热门排序；动图、小说、书签和关注扩展尚未接入。

Pixiv 当前公开内容可匿名读取。受限时可展开「Pixiv 登录文件」，填写自行导出的 Netscape cookies 文件完整路径；HTTP 的普通任务、视觉搜索及重搜均可传 `pixiv_cookies`，CLI 使用 `--pixiv-cookies`，MCP 三个搜图工具支持同名字段，也可在服务环境中配置 `PIXIV_COOKIES`。登录文件只用于 Pixiv 元数据请求，不发送给图片 CDN、模型或 Eagle，不写入任务或公开结果。接口拒绝、限流或超时会停止该来源并保留已有候选；图片下载遭拒绝或限流同样停止后续 Pixiv 请求，其他已选来源继续。

Pixiv 元数据每来源最多 3 个关键词、每词 3 页、40 个请求，单次响应不超过 2 MiB，并遵守来源总时间预算（默认 60 秒、最高 90 秒）。每个作品和图片页都核对来源；媒体重定向仍限定官方图片域、原作品和原页。若本机代理给固定 Pixiv CDN 返回 `198.18.0.0/15` 假 IP，下载前通过现有本机 HTTP 代理和公共 DNS 复核 A/AAAA 均为公网，再使用该代理下载；其他内网地址仍拒绝，不修改系统 DNS 或代理。

X 未填写帖子链接时会使用需求或搜索词自动搜索图片，最多尝试 3 个关键词；填写 X 链接时仅导入指定帖子的图片。两种模式均通过 FxTwitter 公共接口，不需要用户提供 X key 或 Cookie，不导入转发、引用帖图片或视频。公开搜索和图片 CDN 可能分别不可用，以实际候选与文件下载结果为准。

X 搜索返回完整的 HTTP 404 空结果 JSON 时，表示没有匹配结果或上游搜索时间线暂不可用；工作台会继续尝试后续关键词，最多 3 个，不能仅凭此状态判断接口地址失效。当前实测多个常见词及官方示例均无结果，尚未恢复稳定搜图。

花瓣后台直连图片 CDN 可能遇到 HTTP 567。工作台增加了专用 Chrome 浏览器桥，已实测工作台关键词搜索、保存图片和自动导入 Eagle：双击「启动花瓣专用浏览器.command」，首次使用时在该浏览器登录花瓣；按 [本机常驻部署](docs/LOCAL_DEPLOYMENT.md#花瓣专用浏览器) 配置后，在左侧选择「外部平台」并勾选花瓣，即可使用统一搜索流程；如需分类和自动入库，在文字模式勾选「按需求整理成参考集」。来源区显示连接状态，搜集时需保持专用浏览器打开。登录失效或浏览器断开时，任务显示具体失败原因；启用浏览器桥后不会退回后台直连下载。

在搜索描述输入 `@ https://huaban.com/boards/97628846` 可直接采集该画板：自动选择花瓣与外部范围，关闭模型和精准筛选，按界面数量限额保存图片。也可把画板链接填入「指定作者与作品」，支持可选的 `@` 前缀。画板以专用浏览器登录态分页读取，达到数量、读完、取消或访问受限即停止；后续页失败会保留已取得图片，不改为全站关键词搜索。每张图保留采集页和画板来源，收藏者单独记录，不标作原作者。API/CLI/MCP 的 `source_urls` 同样接受画板链接；手动指定时需选择 `huaban`。花瓣的安全验证需由用户在专用浏览器完成。

启动脚本使用本机 `127.0.0.1:9335` 和独立持久资料目录 `~/.config/reference-hub/huaban-profile`；已有该端口的 Chrome 会话时只检查并复用，不操作已有标签页。新的浏览器资料目录需要单独登录，不能继承日常 Chrome 或临时实验资料目录的登录。搜索和下载使用共享专用登录态的隐藏后台页面，不显示在标签栏、不切换标签或激活窗口；完成后仅关闭自己创建的页面，不读取或导出 Cookie。窗口可最小化，请保持专用浏览器进程运行；首次登录或验证仍由用户在可见窗口完成。不支持隐藏页面的 Chrome 会明确报错并提示升级，采集不会改为打开前台页面。浏览器搜索与下载仍可能受花瓣登录、验证、限流和 CDN 变化影响，属于实验支持。

花瓣逐关键词搜索，候选够数后立即停止；后续词失败仍保留前面找到的图片。每次搜索最多 20 秒，整个来源只允许一次瞬时超时或网络错误重试，共用总搜索预算。HTTP 拒绝不重试；下载遇到断开、访问拒绝、限流或 CDN 拦截立即停止，连续两次同类超时或网络错误也停止，工作台继续其他已勾选图源。来源结果分别记录实际下载失败和停止后未请求的数量。

持续失败时可检查专用浏览器的登录或验证提示，稍后重试；也可在工作台勾选 Pinterest、Behance、ArtStation 后重新搜集补充。只选花瓣时如实显示缺额，不会自动添加其他来源。Huaban Downloader 扩展下载、解压后手动导入 Eagle 是人工备选，但扩展同样受花瓣接口和 CDN 限制；目前工作台没有本地 ZIP 上传导入入口。

小红书和抖音使用可选的本机采集服务，不把平台登录态或 Cookie 写入工作台。小红书服务可使用 [xiaohongshu-mcp](https://github.com/xpzouying/xiaohongshu-mcp)，默认 `http://127.0.0.1:18060`；抖音可使用 [TikTokDownloader](https://github.com/JoeanAmier/TikTokDownloader) 的 Web API，默认 `http://127.0.0.1:5555`。可用 `REFERENCE_HUB_XHS_URL`、`REFERENCE_HUB_XHS_TOKEN`、`REFERENCE_HUB_DOUYIN_URL`、`REFERENCE_HUB_DOUYIN_TOKEN` 覆盖本机服务地址和令牌。服务未运行时，状态页和任务会明确提示，不回退到未授权的网页抓取。

Pinterest Cookie 可填写自行准备的 Netscape TXT 或 JSON 文件路径；工具不会自动读取浏览器个人资料或替用户登录。Cookie 内容不会进入模型提示和导出包。图片保留来源，采集参考不代表获得商用授权。

## Eagle 合集与离线导出

管理方式借鉴 [Cosmos 的 Collections & Subcollections](https://help.cosmos.so/en/articles/11717938-collections-subcollections)：**项目合集 → 主题子合集 → 参考图**。合集和子合集对应 Eagle 的真实文件夹，图片、来源、标签和备注写入 Eagle。

打开 Eagle 并载入素材库后，可以在工作台新建合集，或选择已有文件夹作为采集目标。指定子合集时整批归入该处；留空时按 AI 分类复用或创建主题子合集。后续搜集可追加到同一项目。

首页显示本工具使用的合集、封面和数量。进入合集可浏览、筛选图片，编辑名称与描述，设置收藏；这些修改会直接写入 Eagle。点击刷新可读取在 Eagle 中作出的更改。切换素材库后需重新选择目标，旧记录不会导入另一个库。

在左侧选择「文字」与「Eagle 本地」，可跨所有合集、子合集和未归类图片搜索，包含在 Eagle 中已有、未通过本工具导入的素材。文字命中标题、标签、备注和完整合集路径时增加排序权重；结果中的合集路径可以点击返回原合集，收藏仍写入 Eagle。只选择 Eagle 时不创建采集任务、不调用模型、不更改分类。最多检查按创建时间倒序的 2,000 条素材，结果数量由左侧设置（1–60），页面明确显示实际覆盖。

旧的严格文字匹配接口 `/api/eagle/search` 仍供 HTTP/MCP 使用，多个词按 AND 匹配并支持分页；网页搜索入口统一采用视觉搜索的加权召回。

导入使用 Eagle 本机接口，并等待实际入库确认。同一记录重复导入会跳过已确认图片；新任务遇到目标子合集中带相同 SHA 标记的参考图会复用。每条记录首次导入后绑定素材库和目标，再次导入不能用于转移到另一处。Eagle 未打开或导入失败时，下载结果仍保存在本机。

当前支持新建层级、编辑合集、浏览与收藏；已有文件夹改父级、图片多合集归属和自选 Eagle 文件夹封面尚未实现。「搜集记录」里的手动分类和收藏只影响该记录及导出；修改 Eagle 收藏应在「Eagle 合集」中操作。

导出 ZIP 包含分类文件夹、下载原图、`manifest.json` 和 `index.html`。解压后打开 `index.html`，即可离线浏览并跳转来源。采集结果与任务状态在 `data/`，导出文件应保留在被忽略的 `exports/`。

## 命令行与 Codex skill

`run/show/import-eagle/export` 命令使用同一流程，无需先启动网页服务。注意 **`run` 默认进行 AI 分析并导入 Eagle**；仅下载时明确关闭二者：

```bash
./.venv/bin/python reference_cli.py run --brief '咖啡品牌包装，复古配色与大字号排版' --limit 24 --eagle-folder-name '参考图_咖啡品牌'
./.venv/bin/python reference_cli.py run --brief '概念场景参考' --ai codex --no-eagle
./.venv/bin/python reference_cli.py run --brief 'coffee packaging' --ai none --no-eagle
./.venv/bin/python reference_cli.py run --brief 'coffee packaging' --ai none --no-eagle --limit 24 --batch-count 3
./.venv/bin/python reference_cli.py show JOB_ID
./.venv/bin/python reference_cli.py import-eagle JOB_ID --folder-name '参考图_我的项目'
./.venv/bin/python reference_cli.py export JOB_ID --out ./exports/参考图.zip
```

自动化可使用 [请求样例](examples/request.json)，按需要修改后执行：

```bash
./.venv/bin/python reference_cli.py run --request-file examples/request.json
```

请求支持 `brief`、`sources`、`keywords`、`source_urls`、`pixiv_cookies`、`precision`、`discover_following`、`max_following_authors`、`limit`（每批 1–60）、`batch_count`（整数 1–10，默认 1）、`ai_mode`（`api/codex/none`）、`eagle_import` 及 Eagle 目标字段。`source_urls` 选填，支持范围见上方图源表；留空时按需求或搜索词搜索，填写某平台链接时，该平台仅采集指定来源。提供链接须同时勾选对应来源；X 示例：`https://x.com/Designer/status/123456789`。每次最多 10 个链接；X 读取失败时保留其他成功链接的图片并显示警告。请求样例会使用模型接口并导入 Eagle，运行前检查设置。追加已有合集时使用 `eagle_folder_id/eagle_library_key`，整批放入子合集时增加 `eagle_subfolder_id`；ID 与库标识从下面的合集接口获取。

CLI 也支持 `--source x`，用重复的 `--source-url` 传入帖子链接。仅验证采集和下载时使用 `--ai none --no-eagle`；无需为图源连接测试重复运行付费图片分析。

例如只用 X 自动搜图，无需帖子链接：

```bash
./.venv/bin/python reference_cli.py run --brief 'coffee packaging' --source x --ai none --no-eagle --limit 3
```

视觉搜索命令需连接运行中的本机工作台，默认地址为 `http://127.0.0.1:8766`；可用 `--url` 或 `REFERENCE_HUB_URL` 修改。查询只探索和保存搜集记录，需执行选择性导入命令才写入 Eagle。

```bash
./.venv/bin/python reference_cli.py visual-search --image ./reference.png --target eagle
./.venv/bin/python reference_cli.py visual-search --image ./reference.png --text '复古咖啡包装' --target eagle --target external --ai api --wait
./.venv/bin/python reference_cli.py visual-search --image ./layout.png --image ./color.png --text '结合排版和配色找咖啡包装' --target eagle --target external --ai api --wait
./.venv/bin/python reference_cli.py visual-search --image ./reference.png --crop 0.1,0.1,0.6,0.6 --target eagle
./.venv/bin/python reference_cli.py visual-show SEARCH_ID
./.venv/bin/python reference_cli.py visual-search --text '复古咖啡包装' --target external --ai none --limit 24 --batch-count 3 --wait
./.venv/bin/python reference_cli.py visual-retry SEARCH_ID --keyword 'retro coffee packaging' --wait
./.venv/bin/python reference_cli.py visual-retry SEARCH_ID --batch-count 2 --wait
./.venv/bin/python reference_cli.py visual-cancel SEARCH_ID --wait
./.venv/bin/python reference_cli.py visual-search --source artstation --source-url 'https://www.artstation.com/jama' --target external --ai api --precision --focus layout --focus color --must-have '平面海报' --exclude '人物摄影' --min-score 80 --discover-following --max-following-authors 2 --wait
./.venv/bin/python reference_cli.py visual-feedback SEARCH_ID --result-id RESULT_ID --vote dislike --reason '版式太挤'
./.venv/bin/python reference_cli.py visual-retry SEARCH_ID --min-score 85 --wait
./.venv/bin/python reference_cli.py import-visual-eagle SEARCH_ID --result-id RESULT_ID --folder-name '咖啡品牌'
```

`--keyword` 可重复填写，直接按指定外部词采集而跳过关键词规划；启用精准筛选时仍调用模型复核候选。`--wait` 等待外部结果，超时后仍可用 `visual-show` 查询。`--image` 可重复传入最多 4 张，先验证全部文件再上传；CLI 的 `--crop` 仅支持单图，多图逐张裁剪可用网页或 MCP。裁剪以原图的 `x,y,width,height` 比例传入，范围为 0–1。`import-visual-eagle` 只接受该次外部结果的原始 ID，本地 Eagle 结果不应重复导入。

`run`、`visual-search` 和 `visual-retry` 支持 `--batch-count`；新建默认 1，重搜省略时保留原批次数。`--request-file` 使用 JSON 中的 `batch_count`，其他任务参数不覆盖文件。`visual-cancel` 只请求停止原搜索；带 `--wait` 等待后端确认，超时返回码为 2，仍可用 `visual-show SEARCH_ID --wait` 继续查询。

来源链接和 `--focus` 可重复；`--no-precision`、`--no-discover-following` 分别关闭筛选和关注扩展。普通 `run` 同样支持这些精准/来源参数，默认会导入 Eagle，只预览时加 `--no-eagle`。新建时给出筛选条件会启用精准筛选；重搜只改显式参数，未提及的条件保留，原来关闭时用 `--precision` 打开。`visual-feedback` 支持 `like/dislike/none`，只记录用户明确反馈，不调用模型、不导入 Eagle。CLI/MCP 的完整参数及正反例用法见 [AI 调用说明](docs/AI_INTEGRATION.md#指定来源与精准筛选)。

配套 skill 位于 [skills/visual-reference-hub](skills/visual-reference-hub/SKILL.md)。保留它与仓库的连接，或在安装到 Codex 后注明仓库位置，再使用：

> 用 $visual-reference-hub 搜集咖啡品牌包装参考，重点看复古配色与大字号排版，24 张，归入 Eagle 的「咖啡品牌」合集。

## HTTP API

服务启动后可从本机调用。模型配置独立保存，搜图请求无需携带模型密钥。

```bash
curl --noproxy '*' http://127.0.0.1:8766/api/jobs \
  -H 'Content-Type: application/json' \
  -d '{"brief":"咖啡品牌包装，复古配色与大字号排版","sources":["pinterest"],"limit":24,"ai_mode":"api","eagle_import":true,"eagle_folder_name":"参考图_咖啡品牌"}'
```

返回任务 `id` 后用 `GET /api/jobs/{id}` 查询进度。关闭 Eagle 导入时在创建请求中设置 `eagle_import: false`。

| 请求 | 用途 |
| --- | --- |
| `GET /api/status` | 工作台、模型配置、Eagle 和花瓣专用浏览器连接状态；浏览器连通不代表已验证登录 |
| `GET/POST /api/jobs` | 列出记录 / 创建并执行搜集任务 |
| `GET /api/jobs/{id}` | 阶段、图片、分析和入库结果 |
| `POST /api/jobs/{id}/cancel` | 取消尚可取消的任务 |
| `POST /api/jobs/{id}/eagle` | 导入已有记录，首次导入可指定目标 |
| `GET /api/jobs/{id}/export.zip` | 导出分类原图和离线图板 |
| `GET /api/eagle/collections` | 当前库、已使用合集和全部文件夹树；返回 `library_key` |
| `GET /api/eagle/collections/{id}` | 合集、子合集及实际图片 |
| `GET /api/eagle/search?q=包装` | 跨合集图片检索；支持 `library_key/limit/offset`，返回合集路径、分页与扫描截断状态 |
| `POST /api/reference-images` | multipart `file` 上传查询图，返回 1 小时有效的 `image_id` |
| `GET /api/reference-images/{id}` / `.../thumbnail` | 本机查询图 / 缩略图；过期后不可读取 |
| `POST /api/visual-searches` | `image_id/crop` 单图或 `images:[{image_id,crop?}]`（1–4，二者互斥），以及 `text/targets/sources/keywords/ai_mode/library_key/limit/batch_count/offset`；先返回 Eagle 结果，外部后台执行 |
| `GET /api/visual-searches/{id}` | 查询本地结果、外部进度、搜索词、覆盖统计和警告 |
| `POST /api/visual-searches/{id}/external` | 修改 `keywords/text/sources/ai_mode/batch_count` 后开启新一轮外部批次；空 `keywords` 重新理解图片 |
| `POST /api/visual-searches/{id}/cancel` | 请求停止规划、排队及执行中的外部搜索，保留已有结果；继续查询至 `cancelled` |
| `POST /api/visual-searches/{id}/import-eagle` | 选择性导入外部结果：`result_ids`（1–600 个当前外部结果 ID）及 `folder_id/subfolder_id/folder_name/library_key` |
| `POST /api/eagle/collections` | 新建合集：`name/description/parent_id/library_key` |
| `PATCH /api/eagle/collections/{id}` | 修改合集：`name/description/library_key` |
| `PATCH /api/eagle/items/{id}` | 设置收藏：`starred/library_key` |
| `GET/POST /api/settings/ai` | 查看不含密钥的配置 / 保存配置 |
| `GET /api/settings/ai/models` | 用保存的接口获取模型列表，不执行推理 |
| `POST /api/settings/ai/models` | 用草稿 `base_url/api_key` 获取列表，不保存 |
| `POST /api/settings/ai/test` | 发送少量文本测试模型连接 |

Eagle 写入请求使用当前 `library_key` 校验目标库。完整字段和约束见 `app.py` 中的请求模型；开发信息见 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)。

普通 job 返回 `batch_count`、`result_limit` 与 `batches:{current,completed,total,stop_reason,history}`；视觉搜索通过 `external.batches` 返回累计进度。`history` 记录批次序号、状态、保存/重复数量和匹配/待确认快照，不能把某一批完成当作整次任务完成。MCP 同步这些安全计数，不返回私有续搜游标、Cookie 或本机文件路径；`get_job/get_eagle_collection` 的 `limit` 仍是最多 60 条的只读分页。

## 测试与维护

```bash
./.venv/bin/python -m pip install -r requirements-dev.txt
./.venv/bin/python -m pytest tests -q
```

测试使用模拟服务和临时文件，不需要真实模型密钥或 Eagle 素材库。运行依赖固定在 `requirements.txt`。Pinterest 和 Behance 指定作品导入分别使用 [pinterest-dl](https://github.com/sean1832/pinterest-dl) 和 [gallery-dl](https://github.com/mikf/gallery-dl)，X 搜索和公开帖子使用无需登录的 FxTwitter 公开接口；Behance 关键词搜索通过其匿名公开 GraphQL 接口搜索作品并读取 `ImageModule` 图片，不读取用户账号 Cookie；每次最多 3 个关键词、每词 30 个作品，受来源时间上限约束。优先原图，超出 4000 万像素时选接口提供的较小版本；详情受限时仅使用已取得的作品封面，标题会标注，拦截或限流后不继续请求。本机 DNS 含保留 Teredo IPv6 时，仅对固定 Behance 图片 CDN、HTTPS 且存在本机代理的情况，通过 Cloudflare 公共 DNS 复核 A/AAAA；全部地址须为公网，其他内网地址仍拒绝。适配器在 `collectors.py`，项目没有复制这些工具的源码。X 接口只读取帖子文字、作者和 `media.photos` 原图，不读取视频、引用帖或头像；公开搜索、帖子和图片下载是否可用仍取决于平台、接口服务和网络的当前状态。

Eagle 旧版本清除空描述或收藏的兼容逻辑见开发说明。提交问题时可附图源、程序版本和脱敏后的报错，请勿附真实密钥、Cookie、个人素材库或整个 `data/`。

## 平台能力、服务管理与自动登录引导

`GET /api/art-collector/capabilities` 是六个平台的统一能力表，包含登录方式、默认选择、会话边界、仓库入口、极速安装命令和可复制的 Codex 引导提示词。匿名平台可用性仍受网络、限流和风控影响。

小红书可通过 `POST /api/art-collector/xhs/service/install` 异步安装（HTTP 202），`GET /api/art-collector/xhs/service` 查看字节数、总大小、阶段与进度，再通过 `POST .../start` / `POST .../stop` 启停。仅支持 Windows/macOS amd64/arm64；程序、日志与 PID 放在应用数据目录 `services/xiaohongshu/`。首次启动可能下载约 181 MB 浏览器，状态会提示，实际大小由上游决定。不注册系统自启（`autostart_enabled=false`）。只终止本工作台持有进程句柄的服务；工作台重启前请先停止托管服务，重启后不会凭旧 PID 文件误杀进程。已有外部服务不会被接管。

在 Codex 中按 `get_setup_verify` → `get_platform_status` → 必要时 `get_xhs_service_status` / `manage_xhs_service` → `start_platform_login` / `poll_platform_login` → `run_download_preflight` 操作。登录和扫码由本人完成；已保存，会话过期或平台验证时需重新登录。完整步骤见 [使用指南](docs/USER_GUIDE_CODEX.md) 与 [配套 Skill](skills/visual-reference-hub/SKILL.md)。
