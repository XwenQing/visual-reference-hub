# 参考图工作台 · Visual Reference Hub

描述设计需求，自动拆成中英搜索词，跨平台搜集参考图，下载去重，再用视觉模型生成分类、标签、配色、相关性评分和参考理由。结果可以导入 Eagle，以项目合集和主题子合集管理，也可以导出离线图板。

工作台包含本机网页、HTTP API、命令行和配套 Codex skill。模型接口和采集数据保存在自己的电脑上，仓库不包含密钥、Cookie 或采集图片。

## 安装与启动

需要 **Python 3.12 或更高版本**。当前实际验证环境为 macOS；两个 `.command` 脚本供 macOS 使用。Eagle 功能需要安装并打开 [Eagle](https://eagle.cool/)，载入目标素材库。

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

## 图源范围

| 图源 | 当前支持范围 |
| --- | --- |
| Pinterest | 关键词搜图，保留 Pin 来源；匿名访问受限时支持用户提供 Cookie 文件 |
| ArtStation | 英文关键词搜索；详情受限时可能只取得作品封面，并注明 |
| 花瓣 | 实验支持；搜索可能返回候选，但图片 CDN 可能拒绝下载，默认关闭 |
| Behance | 指定 `behance.net/gallery/...` 公开作品链接导入，需勾选图源并提供链接 |
| X（Twitter） | 指定公开帖子链接导入图片（`x.com/.../status/...` 或 `twitter.com/.../status/...`）；不做关键词搜索 |

默认选择 Pinterest 和 ArtStation。Pinterest 画板链接和 Behance 关键词搜索尚未接入；小红书、微博、ShotDeck、新片场暂缓接入，因为匿名搜索、作品接口或媒体下载需要登录、签名或订阅。X 只处理用户明确提供的公开帖子链接，不抓取时间线、搜索结果或视频。平台接口和访问限制会变化，以实际任务结果为准。

Pinterest Cookie 可填写自行准备的 Netscape TXT 或 JSON 文件路径；工具不会自动读取浏览器个人资料或替用户登录。Cookie 内容不会进入模型提示和导出包。图片保留来源，采集参考不代表获得商用授权。

## Eagle 合集与离线导出

管理方式借鉴 [Cosmos 的 Collections & Subcollections](https://help.cosmos.so/en/articles/11717938-collections-subcollections)：**项目合集 → 主题子合集 → 参考图**。合集和子合集对应 Eagle 的真实文件夹，图片、来源、标签和备注写入 Eagle。

打开 Eagle 并载入素材库后，可以在工作台新建合集，或选择已有文件夹作为采集目标。指定子合集时整批归入该处；留空时按 AI 分类复用或创建主题子合集。后续搜集可追加到同一项目。

首页显示本工具使用的合集、封面和数量。进入合集可浏览、筛选图片，编辑名称与描述，设置收藏；这些修改会直接写入 Eagle。点击刷新可读取在 Eagle 中作出的更改。切换素材库后需重新选择目标，旧记录不会导入另一个库。

导入使用 Eagle 本机接口，并等待实际入库确认。同一记录重复导入会跳过已确认图片；新任务遇到目标子合集中带相同 SHA 标记的参考图会复用。每条记录首次导入后绑定素材库和目标，再次导入不能用于转移到另一处。Eagle 未打开或导入失败时，下载结果仍保存在本机。

当前支持新建层级、编辑合集、浏览与收藏；已有文件夹改父级、图片多合集归属和自选 Eagle 文件夹封面尚未实现。「搜集记录」里的手动分类和收藏只影响该记录及导出；修改 Eagle 收藏应在「Eagle 合集」中操作。

导出 ZIP 包含分类文件夹、下载原图、`manifest.json` 和 `index.html`。解压后打开 `index.html`，即可离线浏览并跳转来源。采集结果与任务状态在 `data/`，导出文件应保留在被忽略的 `exports/`。

## 命令行与 Codex skill

命令行使用同一流程，无需先启动网页服务。注意 **CLI 默认进行 AI 分析并导入 Eagle**；仅下载时明确关闭二者：

```bash
./.venv/bin/python reference_cli.py run --brief '咖啡品牌包装，复古配色与大字号排版' --limit 24 --eagle-folder-name '参考图_咖啡品牌'
./.venv/bin/python reference_cli.py run --brief '概念场景参考' --ai codex --no-eagle
./.venv/bin/python reference_cli.py run --brief 'coffee packaging' --ai none --no-eagle
./.venv/bin/python reference_cli.py show JOB_ID
./.venv/bin/python reference_cli.py import-eagle JOB_ID --folder-name '参考图_我的项目'
./.venv/bin/python reference_cli.py export JOB_ID --out ./exports/参考图.zip
```

自动化可使用 [请求样例](examples/request.json)，按需要修改后执行：

```bash
./.venv/bin/python reference_cli.py run --request-file examples/request.json
```

请求支持 `brief`、`sources`、`keywords`、`source_urls`、`limit`（1–60）、`ai_mode`（`api/codex/none`）、`eagle_import` 及 Eagle 目标字段。Behance 和 X 必须在 `source_urls` 中提供对应的公开链接，并同时勾选来源；X 示例：`https://x.com/Designer/status/123456789`。该样例会使用模型接口并导入 Eagle，运行前检查设置。追加已有合集时使用 `eagle_folder_id/eagle_library_key`，整批放入子合集时增加 `eagle_subfolder_id`；ID 与库标识从下面的合集接口获取。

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
| `GET /api/status` | 工作台、模型配置和 Eagle 连接状态 |
| `GET/POST /api/jobs` | 列出记录 / 创建并执行搜集任务 |
| `GET /api/jobs/{id}` | 阶段、图片、分析和入库结果 |
| `POST /api/jobs/{id}/cancel` | 取消尚可取消的任务 |
| `POST /api/jobs/{id}/eagle` | 导入已有记录，首次导入可指定目标 |
| `GET /api/jobs/{id}/export.zip` | 导出分类原图和离线图板 |
| `GET /api/eagle/collections` | 当前库、已使用合集和全部文件夹树；返回 `library_key` |
| `GET /api/eagle/collections/{id}` | 合集、子合集及实际图片 |
| `POST /api/eagle/collections` | 新建合集：`name/description/parent_id/library_key` |
| `PATCH /api/eagle/collections/{id}` | 修改合集：`name/description/library_key` |
| `PATCH /api/eagle/items/{id}` | 设置收藏：`starred/library_key` |
| `GET/POST /api/settings/ai` | 查看不含密钥的配置 / 保存配置 |
| `GET /api/settings/ai/models` | 用保存的接口获取模型列表，不执行推理 |
| `POST /api/settings/ai/models` | 用草稿 `base_url/api_key` 获取列表，不保存 |
| `POST /api/settings/ai/test` | 发送少量文本测试模型连接 |

Eagle 写入请求使用当前 `library_key` 校验目标库。完整字段和约束见 `app.py` 中的请求模型；开发信息见 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)。

## 测试与维护

```bash
./.venv/bin/python -m pip install -r requirements-dev.txt
./.venv/bin/python -m pytest tests -q
```

测试使用模拟服务和临时文件，不需要真实模型密钥或 Eagle 素材库。运行依赖固定在 `requirements.txt`。Pinterest 和 Behance 采集分别使用 [pinterest-dl](https://github.com/sean1832/pinterest-dl) 和 [gallery-dl](https://github.com/mikf/gallery-dl)，X 公开帖子使用无需登录的 FxTwitter 公开接口；适配器在 `collectors.py`，项目没有复制这些工具的源码。X 接口只读取帖子文字、作者和 `media.photos` 原图，不读取视频、引用帖或头像；公开帖子是否可读取仍取决于 X 和接口服务的当前状态。

Eagle 旧版本清除空描述或收藏的兼容逻辑见开发说明。提交问题时可附图源、程序版本和脱敏后的报错，请勿附真实密钥、Cookie、个人素材库或整个 `data/`。
