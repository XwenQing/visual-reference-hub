# 参考图工作台（Visual Reference Hub）Windows / macOS & Codex 图文使用指南

> 适用版本：**v0.19.0+** · 双端一致体验（Windows 10/11 & macOS 13+）
> GitHub 仓库：<https://github.com/XwenQing/visual-reference-hub>

本指南面向**第一次接触本工作台、主要使用 Codex（或兼容 MCP 的 AI 助手）**的用户，完整说明安装前提、一键部署、每日自动搜集、平台一次扫码/登录持久化与注意事项。

---

## 一、前期准备与使用前提（必读）

开始安装前，请先确认你的电脑满足以下 4 项条件：

| 项目 | 最低要求 / 说明 | 是否必须 |
| :--- | :--- | :--- |
| **操作系统** | Windows 10/11 (x64) 或 macOS 13+ (Apple Silicon / Intel) | 必须 |
| **Eagle 素材软件** | 安装并打开 [Eagle](https://eagle.cool/)，载入目标素材库（默认本机 `localhost:41595`） | 入库 Eagle 必须 |
| **Google Chrome / Edge** | 用于微博手机扫码、Pixiv 一次登录、花瓣专用隔离浏览器（**绝不读取日常个人浏览器 Cookie**） | 用微博/Pixiv/花瓣时必须 |
| **Codex CLI 或视觉模型 API** | 安装 Codex CLI 并执行 `codex login` 完成登录，或在工作台填写自己的兼容模型 API Key | 启用 AI 拆词/审图必须 |
| **Python 3.12 / uv** | 源码一键安装会自动通过 `uv` 或 Python 3.12 创建独立 `.venv`；使用 Releases 安装包则无需系统 Python | 源码安装需要 |

### 重要注意事项（先看清边界，避免误踩坑）
1. **自动定时前提**：Windows 计划任务（`Task Scheduler`）与 macOS `LaunchAgent` 都在用户桌面会话下运行。**到点时电脑需处于开机唤醒并已登录状态**；休眠或关机期间不会触发抓取。
2. **Eagle 未开不会丢图**：如果到点巡检时 Eagle 没打开，筛选通过的原图会自动进入本地离线暂存队列（`pending`），打开 Eagle 后在「画师日更」点一下**「一键补导」**，或等下次定时启动时自动补写。
3. **本机回环安全**：工作台默认只监听 `127.0.0.1:8766`，严禁直接暴露到公网；所有密钥与登录 Cookie 仅保存在本机隔离目录，绝不上传仓库或发送给无关第三方。
4. **网络与平台风控**：访问 Pinterest、ArtStation、X、Pixiv 时需确保本机网络可达；遇到平台验证或限流时，工作台会自动熔断当前平台并继续其余健康平台，不会死循环硬撞。

---

## 二、三种安装方式（推荐方式 A）

### 方式 A：GitHub 一行命令全自动安装（最省事 · 自动配好工作台 + Codex + 每日定时）

#### Windows（PowerShell）
右键开始菜单打开 **Windows PowerShell**，粘贴并回车：

```powershell
irm https://raw.githubusercontent.com/XwenQing/visual-reference-hub/main/scripts/install.ps1 | iex
```

#### macOS（终端）
打开 **Terminal（终端）**，粘贴并回车：

```bash
curl -fsSL https://raw.githubusercontent.com/XwenQing/visual-reference-hub/main/scripts/install.sh | bash
```

**一键脚本会自动完成以下全部工作（Windows 与 macOS 1:1 同步）**：
1. 克隆或更新仓库至 `~/VisualReferenceHub`（可通过环境变量 `REFERENCE_HUB_INSTALL_DIR` 自定义目录）；
2. 创建独立 Python 3.12 虚拟环境 `.venv`，安装 `requirements.txt` 与 `requirements-mcp.txt`；
3. 注册本机开机自启后台服务（固定监听 `http://127.0.0.1:8766`，Windows 下通过隐藏脚本运行、不弹黑框）；
4. 自动把 `visual-reference-hub` 注册进 **Codex MCP**，并将配套 `SKILL.md` 安装到 `~/.codex/skills/` 与 `~/.agents/skills/`；
5. 自动注册每日定时搜集任务（默认北京时间 `09:00, 21:00`），并自动在浏览器打开 `http://127.0.0.1:8766/`。

---

### 方式 B：下载 GitHub Releases 桌面安装包（免 Python 环境）
前往仓库 [Releases 页面](https://github.com/XwenQing/visual-reference-hub/releases) 下载对应安装包：
- **Windows**：`ReferenceDesk-<版本>-windows-x64-setup.exe`（双击安装即可，自带 Python 运行时与 MCP 入口）
- **macOS**：`ReferenceDesk-<版本>-macos-arm64.dmg`（Apple Silicon）或 `macos-x64.dmg`（Intel）

---

### 方式 C：源码目录双击脚本（适合已下载源码压缩包的用户）

| 操作 | Windows 双击文件 | macOS 双击文件 |
| :--- | :--- | :--- |
| 1. 安装依赖 | `安装依赖_Windows.bat` | `安装依赖.command` |
| 2. 一键接入 Codex + 开机常驻 + 定时 | `一键配置Codex接入与每日自动搜集_Windows.bat` | `一键配置Codex接入与每日自动搜集_macOS.command` |
| 3. 手动打开工作台 | `启动参考图工作台_Windows.bat` | `启动参考图工作台.command` |
| 4. 启动花瓣专用浏览器（可选） | `启动花瓣专用浏览器_Windows.bat` | `启动花瓣专用浏览器.command` |

---

## 三、首次打开工作台：5 步图文上手流程

### 第 1 步：合集主页体检与 Codex 快捷配置
打开 `http://127.0.0.1:8766/` 进入 **Eagle 合集** 主页：
- 点击右上角黄色 **「新手 / Codex」** 按钮可随时打开 4 项实时体检弹窗（检测 Eagle、Codex 登录、平台持久登录、每日定时状态），并一键复制本机专属的 `codex mcp add` 命令。
- 顶部 4 格遥测条实时汇总 Eagle 素材量、项目合集、画师日更数与任务轮次；按 `Ctrl+K`（Mac 为 `⌘K`）可立即筛选合集，按数字键 `1–4` 快速切换四大视图。

![Eagle 合集主页与双明度布局](images/01-collections.png)

---

### 第 2 步：进入「画师日更」，选平台、目标文件夹与张数
切到顶部 **「画师日更」** 标签：
1. 若顶部提示未建目录，先点一下 **「一键建好 00–07 分类目录」**。
2. 勾选要搜集的平台（默认直连 **ArtStation + Pinterest + X**，也支持 **Pixiv / 微博 / 小红书 18060**），或直接点上方「快捷方案」（如 `日更精品 · 30张` / `全平台深度 · 60张`）。
3. 在 **「导入到 Eagle 目标文件夹」** 下拉框中：保留默认（自动智能分类到 00–07）或指定任意已有 Eagle 文件夹。
4. 在 **「每次收图张数」** 可点 `10 / 20 / 30 / 50 / 80 张` 或直接在输入框填写任意 `1–100` 张，点 `+10` 快速增量。
5. 展开底部的 **「每天自动巡检时间」**，保持 **「保存定时同步当前已选平台、收图张数与 Eagle 目标文件夹」** 勾选，点击 **「保存定时」**，系统定时任务即按你的界面偏好每日无人值守执行。

![画师日更控制台：三平台状态、一键预设、目录与张数选择](images/02-daily-collect.png)

---

### 第 3 步：微博手机扫码 & Pixiv 一次登录（永久保持免再登）
- **微博**：点击「手机扫码登录」，工作台会在后台独立隔离的 Chrome 中拉取官方二维码并展示在页面内。用**手机微博 App 扫一扫确认一次**后，会话自动落盘持久化，后续每日定时搜图与主动检索都无需再扫。
- **Pixiv**：点击「登录并记住」，会弹出独立专用 Chrome 窗口直达 Pixiv 官方登录页（支持手机 Passkey 通行密钥、邮箱验证码或账号密码），登录成功一次后同样持久保留，主搜图与画师日更自动复用。
- **小红书**：若需要使用小红书搜图，需在本机运行 `xiaohongshu-mcp`（默认 `127.0.0.1:18060`），状态条会实时显示在线或未启动。

![微博手机扫码持久化登录面板](images/03-weibo-qr.png)

---

### 第 4 步：专业看图灯箱（Pro Lightbox）与搜索精选
在任意合集、搜集记录或「搜索结果」页点击图片卡片，即可打开专业看图灯箱：
- 支持 **`1:1 原图 / 适应`** 像素级缩放（双击图片也可快速切换）。
- 支持 **`←` / `→` 方向键** 或顶部箭头连续翻页，并实时展示分辨率、画幅比例、来源、AI 匹配分与画面提取主色盘。
- 在「搜索结果」页支持 **「一键全选推荐」** 后批量导入到当前选定的 Eagle 项目合集。

![专业看图灯箱与图像遥测面板](images/04-lightbox.png)

---

### 第 5 步：自进化观测台（让工作台越用越懂你）
随着你不断在 Eagle 标星/移库、或在搜索结果点击「喜欢 / 不喜欢」，向下滚动到「画师日更」Card 3 **自进化观测台**：
- 查看各平台真实通过率与均分遥测；
- 点 **「记录习惯并生成建议」** 或 **「安全自动调优」**（受护栏严格限制，单步调整幅度不超过 `±0.15`，绝不会因偶发手滑跑偏）；
- 也可以在右侧种子权重榜直接点击 `↑` / `↓` / `冷却` 手动调控特定画师或搜索词权重，系统会自动提炼高表现 **推荐搜词** 供下次一键复用。

![自进化观测台：平台产出遥测与种子权重调控](images/05-evolution-observatory.png)

---

## 四、让 Codex 每日协同工作台（常用指令示例）

完成一键脚本安装（或点击工作台「新手 / Codex」复制 `codex mcp add ...` 命令执行）并新开一个 Codex 会话后，你就可以直接用自然语言让 Codex 驱动工作台：

1. **检查定时与今日收获**：
   > 「帮我检查一下参考图工作台今天的画师日更状态和 Eagle 入库情况，如果有待补导的图帮我补导进去。」
2. **让 Codex 按指定审美做跨平台搜图并入库**：
   > 「用 visual-reference-hub 帮我搜一组赛博新工业 UI 与高对比机甲场景参考，先查本地 Eagle 已有素材，再从 ArtStation 和 Pinterest 搜 30 张，精筛后整理到 Eagle 的《新项目参考》合集。」
3. **让 Codex 调整每日自动巡检时间与偏好**：
   > 「把画师日更的自动定时改成每天 08:30 和 20:30，同步我当前选好的平台和 30 张配置。」
4. **手动测试脚本状态（排错用）**：
   - 检查常驻服务：`./.venv/bin/python local_service.py status`（Windows 用 `.\.venv\Scripts\python.exe local_service.py status`）
   - 预览 Codex 配置：`./.venv/bin/python scripts/setup_codex.py --dry-run --json`

---

## 五、常见问题排错

| 现象 | 原因与解决方法 |
| :--- | :--- |
| Windows 双击或运行 PowerShell 提示禁止执行脚本 | 先在当前 PowerShell 窗口执行 `Set-ExecutionPolicy -Scope Process Bypass` 后再粘贴一键安装命令。 |
| 点击微博扫码提示找不到 Chrome | 请确认已安装 Google Chrome 或 Microsoft Edge；如装在非默认盘符，可设置环境变量 `REFERENCE_HUB_CHROME_PATH` 指向 `chrome.exe` 完整路径。 |
| 定时到点没有新图进入 Eagle | ① 确认电脑当时处于开机唤醒且登录状态；② 展开「画师日更」检查是否有待补导队列（Eagle 未打开时会先暂存）；③ 查看日志：macOS 在 `~/Library/Logs/VisualReferenceHub/`，Windows 在 `%LOCALAPPDATA%\VisualReferenceHub\logs\`。 |
| Codex 里看不到 `visual-reference-hub` 工具 | 确认工作台 8766 服务正在运行（打开 `http://127.0.0.1:8766/api/status` 能返回 JSON），执行 `codex mcp list` 检查注册项，并**重新开启一个新的 Codex 对话**。 |
| 花瓣搜索提示浏览器桥未连接 | 请运行「启动花瓣专用浏览器」（监听 `9335` 端口）并在专用窗口内登录花瓣，采集期间保持该浏览器进程运行（可最小化）。 |
