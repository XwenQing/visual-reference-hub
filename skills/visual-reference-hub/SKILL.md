---
name: visual-reference-hub
description: 根据设计需求跨平台搜集参考图或对标图，通过模型 API 或本机 Codex 看图分类、去重并保存来源，追加到 Eagle 项目合集与主题子合集，或导出离线参考图板。适合包装、海报、电商视觉、摄影与概念场景参考搜集。
---

# 参考图工作台

先定位包含 `reference_cli.py` 和 `app.py` 的仓库根目录。skill 保留在仓库中时，根目录是本 skill 目录的上两级；独立复制安装后使用用户提供的仓库位置。使用仓库的 `.venv/bin/python`，配置和完整操作说明见仓库 `README.md`。不要继承其他用户的接口或运行数据。

## 搜集流程

保留用户的需求、排除项和参考用途，使用同一完整 brief。数量未指定时取 24 张，上限 60。优先 Pinterest；场景、插画和概念设计可搭配 ArtStation。花瓣目前图片下载受限，默认不加入；用户指定时可以尝试，并如实显示失败。Behance 仅在有指定作品链接时加入。X（Twitter）仅在用户提供公开帖子链接时加入，支持帖子中的图片，不做关键词搜索。没有适配器的平台如实说明。

Eagle 导入、新建合集、编辑与收藏会写入用户的实际素材库。按用户本次要求和已有授权设置 `eagle_import`，不能继承示例或其他用户的授权；仅需搜集或导出时明确设为 `false`，因为 CLI 和请求模型默认导入。

把请求通过文件工具写成临时 UTF-8 JSON，再运行仓库内的 `reference_cli.py run --request-file <文件路径>`。不要把原始需求拼成 shell 代码。下例用于用户已要求存入 Eagle 的任务：

```json
{"brief":"咖啡品牌包装和海报，复古配色、大字号排版，排除人物照片","sources":["pinterest"],"limit":24,"ai_mode":"api","eagle_import":true,"eagle_folder_name":"参考图_咖啡品牌"}
```

`keywords` 可追加中英搜索词；`source_urls` 用于 Behance 作品链接和 X/Twitter 公开帖子链接（例如 `https://x.com/Designer/status/123456789`），并且必须同时在 `sources` 中选择对应来源。`ai_mode: api` 使用用户已配置的模型接口；用户选择本机时用 `codex`，使用当前 ChatGPT 登录和默认模型的共享用量。跳过 AI 时选 `none`。模型模式不能在失败后静默切换。尚未配置模型时先完成配置，不为验证配置创建重复的收费图片任务。

项目合集和主题子合集是 Eagle 的真实文件夹。用户指定已有项目时先读取 `/api/eagle/collections`，按实际 ID 与当前 `library_key` 设置 `eagle_folder_id/eagle_library_key`；指定主题时增加 `eagle_subfolder_id`，整批归入该处。子合集留空时按 AI 分类复用或新建主题子合集。新项目用 `eagle_folder_name` 按项目命名。不指定名称或 ID 时工具兼容生成独立文件夹。同一记录再次导入沿用首次目标，不会重复提交或转移已有图片。Eagle 需打开并载入素材库。

工作台首页以合集封面、数量和子合集浏览 Eagle 当前图片，名称、描述和收藏写入 Eagle；搜集记录用于进度与离线导出。已有文件夹移动、图片多合集归属和自选 Eagle 封面未实现，不得声称完整复制 Cosmos 的所有功能。不要为展示新管理方式重新触发付费模型任务；先使用已有 Eagle 图片验收。

命令可能耗时数分钟。等待运行完成，适时查看 `data/<参考集ID>/job.json` 的阶段，不为状态查询重复创建任务。前台网页也会显示任务进度。

完成后读任务 JSON，检查来源结果、警告、图片实际数量、`analysis_status` 与 `eagle` 入库确认。按任务挑选代表图片，通过 `view_image` 检查。不能把需求拆解、候选 URL、文件下载、模型配置齐全或提交 Eagle API 的 success 当作实际分类或入库完成。

需要离线包时运行 `reference_cli.py export <参考集ID> --out <绝对路径.zip>`，导出分类图片、来源清单和离线 `index.html`。返回实际结果、Eagle 目标或导出文件，明确任何未完成部分。网页使用 `启动参考图工作台.command`，或显示正在运行的本机工作台 URL。

也可通过现有网页服务的 `POST /api/jobs` 执行相同 JSON 请求，`GET /api/jobs/<id>` 查询阶段；`POST /api/jobs/<id>/eagle` 导入已有参考集。或使用 `reference_cli.py import-eagle <id> --folder-name <名称>`，无需常驻服务。详细接口见项目 README。

模型配置位于本机被忽略的 `config/ai.json`，可引用已有密钥文件或保存用户输入的本机密钥。不要将密钥值写入请求文件、任务、提示或输出；查看设置使用不含密钥的 `/api/settings/ai`。`GET /api/settings/ai/models` 根据已保存接口获取模型列表，不运行推理；网页支持下拉选择和手动填写，选择后保存才生效。更换接口需提供该接口密钥，不自动转发旧密钥。模型列表不代表支持图片输入。更换提供方或密钥时尊重用户选择，不能为测试反复新建图片任务。

## 采集边界

Pinterest 当前支持关键词搜图；画板链接未接入。ArtStation 详情受限时可能只有作品封面，标题会标记。Behance 指定作品链接和 X 公开帖子图片导入为实验支持。X 仅接受 `x.com` / `twitter.com` 的 `/status/<数字>` 或 `/i/web/status/<数字>` 链接；`/photo`、搜索页、用户页和视频会被拒绝或跳过。一个图源失败后允许其他图源完成，不持续重复撞失败来源。

匿名 Pinterest 采集先行。需要登录时告知用户当前限制；工具不会自动导出浏览器 Cookie。仅在用户主动提供路径时传入 `pinterest_cookies`。不要将 Cookie、私密登录页内容写入需求、交接或模型输入。

图片保留来源用于参考。不要声称采集图片自带商用授权，不要生成伪造来源、分类或下载数量。
