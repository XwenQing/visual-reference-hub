---
name: visual-reference-hub-auth
description: 参考图工作台（Visual Reference Hub）全平台登录与接入指南。完整说明各搜索平台（ArtStation、Pinterest、X/Twitter、Behance、Pixiv、微博、小红书、花瓣、抖音）的登录要求、会话有效期、本机服务依赖、扫码/浏览器/Cookie 登录流程，以及如何通过本机 MCP 工具逐步引导用户完成登录与下载链路预检。
---

# 参考图工作台 — 全平台登录与接入指南

工作台默认在每次「画师日更」与「找参考图」时**自动全选所有平台并行检索**，并将登录与预检入口收纳在「平台连接状态与下载链路预检」折叠栏及右上角「⚙ 设置与接入 → 平台登录」中。某个需登录平台未就绪时，其他可用平台会继续正常工作，不会阻断整轮搜集。

当用户希望开通某个受限平台、重新登录过期会话、排查下载失败，或粘贴工作台引导提示词时，按本 Skill 逐步执行。

---

## 一、全平台登录状态与接入一览

| 平台 | 是否需要登录 | 接入方式 | 会话有效期与边界 |
| :--- | :--- | :--- | :--- |
| **ArtStation** | 不需要（免登录公开） | 公开接口直连 | 无需账号；受网络代理与站点限流影响；支持公开关注一层扩展 |
| **Pinterest** | 不需要（默认匿名公开） | 公开接口直连 | 无需账号；受代理风控影响；仅在用户主动提供时可选用 `pinterest_cookies` |
| **X / Twitter** | 不需要（公开实验源） | 公开时间线 / 公开帖 | 无需账号；受上游限流影响，返回 404/空时自动跳过，不反复撞接口 |
| **Behance** | 不需要（公开实验源） | 公开作品检索 / 指定链接 | 无需账号；受上游 403/限流影响，详情受限时保留封面 |
| **Pixiv** | **建议登录** | 专用浏览器登录 或 Netscape `cookies.txt` | 未登录结果受限；登录态保存在本机应用数据目录，**会话过期或触发验证时需重新登录** |
| **微博** | **建议扫码登录** | 手机微博 App 扫码 | 未登录仅支持部分公开帖；二维码限时有效（过期需 `refresh=true`），**会话过期或风控时需重扫** |
| **小红书** | **必须（本机服务 + 扫码）** | 本机 `xiaohongshu-mcp` 服务（默认 `18060`） | 首次安装会下载约 181 MB 浏览器依赖；**服务启动 ≠ 登录成功**，需在服务支持的界面扫码 |
| **花瓣** | **需专用浏览器登录** | 专用 Chrome 调试口（默认 `9335`） | 保持专用 Chrome 运行（可最小化），在可见窗口登录/过验证，采集走后台隐藏页，不读日常浏览器 Cookie |
| **抖音（工作台内置）** | **需本机采集服务** | 本机 `TikTokDownloader` Web API | 在 TikTokDownloader 中配置账号态并保持在线；只保存图集图片与视频封面，不下载视频 |
| **抖音（官方 CLI，可选）** | **个人号扫码（1 天有效）** | 官方 `douyin-open-cli`（v1.0.8+） | 支持 `auth login --begin` / `--complete` 非阻塞扫码；**单次授权仅 24 小时有效**，仅限个人账号 |

---

## 二、标准排查与引导登录步骤（MCP 优先）

工作台默认运行在 `http://127.0.0.1:8766`。优先使用已接入的 `visual-reference-hub` 本机 MCP 工具，**严禁读取、打印或导出用户日常浏览器的 Cookie 文件或凭据**。

### 第 1 步：体检与刷新各平台真实状态
1. 调用 `get_setup_verify()`，检查 Python、Eagle、数据目录与网络基础环境，先汇报任何硬阻塞项。
2. 调用 `get_platform_status(refresh=true)`，获取 ArtStation、Pinterest、X/Twitter、Pixiv、微博、小红书的实时状态（区分 `online` / `logged_in` / `needs_login` / `not_running` / `timeout_unknown`）。
3. 明确告知用户当前哪些免登录平台已经可直接用、哪些平台待登录或待启动服务，询问用户本次要登录哪些平台。**绝不擅自启动或弹出用户未选择的平台窗口。**

### 第 2 步：按平台逐一完成登录

#### A. Pixiv（专用浏览器登录 / 备用 Cookie）
1. 调用 `start_platform_login(platform="pixiv")`：工作台会唤起专用隔离浏览器打开 Pixiv 登录页。
2. 提示用户本人在弹出的专用窗口中完成登录与人机验证。
3. 每 2–5 秒调用 `poll_platform_login(platform="pixiv")`，直到返回 `logged_in: true`。
4. 若等待约 2 分钟仍未完成，礼貌告知处于「待用户操作」状态，不再反复弹窗，等用户确认后再轮询。
5. 备用方式：若用户已有自己导出的 Netscape `cookies.txt`，引导用户在工作台「⚙ 设置与接入 → 平台登录」或折叠栏内填入路径保存，切勿在对话中贴出文件内容。

#### B. 微博（手机 App 扫码）
1. 调用 `start_platform_login(platform="weibo")`。
2. 告知用户在工作台「平台连接状态与下载链路预检」或「⚙ 设置与接入 → 平台登录」查看二维码，并用手机微博 App 扫码确认（MCP 不会把二维码原图直接塞进纯文本日志）。
3. 每 2–5 秒调用 `poll_platform_login(platform="weibo")` 核验登录状态。
4. 若状态返回二维码过期（`qr_expired`），显式调用 `start_platform_login(platform="weibo", refresh=true)` 刷新后继续轮询。

#### C. 小红书（本机 `xiaohongshu-mcp` 服务 `18060` + 扫码）
1. 调用 `get_xhs_service_status()` 查看安装状态、进程状态与登录状态。
2. 若未安装：调用 `manage_xhs_service(action="install")`，并每 2–5 秒轮询 `get_xhs_service_status()` 直到 `ready` 或 `failed`。
   - **重要提示**：首次安装会下载约 **181 MB** 的无头浏览器依赖，请向用户清楚播报当前阶段与实际已下载字节数；若安装失败，说明原因并停止，**绝不死循环重装**。
3. 若已安装但未运行：调用 `manage_xhs_service(action="start")`，继续轮询直到服务在线（`online: true`）。
4. 服务在线但 `logged_in: false` 时：明确提示用户**服务启动不等于已登录**，请用户在小红书本机服务支持的扫码界面完成扫码，随后再调用 `get_platform_status(refresh=true)` 复核。

#### D. 花瓣（专用 Chrome 调试窗口 `9335`）
1. 确认工作台已启用 `HUABAN_BROWSER_CDP_PORT=9335`（通过状态接口查看 `huaban_browser.enabled` 与 `connected`）。
2. 引导用户在工作台打开的专用 Chrome 可见窗口中登录花瓣账号并处理验证；登录后窗口可最小化，但不要关闭进程。
3. 如遇 `background_unavailable` 或频繁 401/403，如实报告错误码，不把 CDN 拦截直接误报成“未登录”。

#### E. 抖音（官方 `douyin-open-cli` 优先 / 兼容 `TikTokDownloader`）
- **方式 1（推荐 · 工作台深度集成官方 `douyin-open-cli` v1.0.8+）**：
  - 安装指南：`https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/douyin-open-cli-installation-guide.md`（macOS/Linux 默认 `~/.local/bin/douyin-open-cli`，Windows 默认 `%LOCALAPPDATA%\douyin-open-cli\bin\douyin-open-cli.exe`）。
  - **工作台弹窗扫码**：打开右上角「⚙ 设置与接入 → 平台登录」或「管理平台登录 / 小红书服务」→ 切换到 **「抖音 (CLI)」** → 点击「获取 / 刷新二维码」，用手机抖音 App「扫一扫」确认即可。
  - **MCP 自动引导**：可像 Pixiv/微博一样直接调用 `start_platform_login(platform="douyin")` 触发 `douyin-open-cli auth login --begin`，提示用户在工作台扫码，再按 3 秒以上间隔串行轮询 `poll_platform_login(platform="douyin")`（底层串行调用 `auth login --complete`，禁止并发轮询）。
  - **检索能力**：本机已安装并登录 `douyin-open-cli` 后，「找参考图」中的抖音来源会自动走官方 V3 图文/综合搜索（`search image-text` / `search all`）与作品详情（`video get`），只保存图集图片与视频封面，严格校验抖音 CDN 白名单，不下载视频。
  - **关键限制**：仅支持个人号，**单次扫码授权有效期固定为 24 小时（1 天）**，过期需重扫；因此不建议依赖它跑无人值守的隔夜日更定时任务。
- **方式 2（兼容 · 本机 `TikTokDownloader` Web API）**：
  - 若环境变量设置了 `DOUYIN_COLLECTOR_URL` 或本机已运行 TikTokDownloader（默认 `127.0.0.1:5555`），工作台仍完整兼容原有 `/douyin/search/general` 与 `/douyin/detail` 路径。

### 第 3 步：下载链路预检（防代理 / Fake-IP 拦截）
完成所需平台登录后，调用：
```text
run_download_preflight(platforms=[用户关心的平台列表])
```
核验核心图床域名（如 `i.pximg.net`、`wx1.sinaimg.cn`、`sns-webpic-qc.xhscdn.com`、`i.pinimg.com`、`cdnb.artstation.com`）的 DNS 与 HTTPS 连通性：
- 若命中 Clash / TUN Fake-IP（`198.18.0.0/15` 或 `2001:2::/48`），确认工作台白名单已放行，不再误判为内网 SSRF。
- 若返回 `dns_failed` / `timeout` / `http_error`，如实报告失败域名与代理排查建议。

### 第 4 步：诚实回报（四维拆分）
汇报结果时必须分开说清：
1. **依赖/服务安装**：是否已安装（如小红书 `18060` 服务）。
2. **服务在线状态**：本机服务或专用浏览器是否正在运行。
3. **账号会话状态**：`logged_in` / `needs_login` / `timeout_unknown`（明确注明：本地有保存状态不等于当次一定不被平台临时风控）。
4. **下载链路预检**：各目标平台图床域名是否实测通过。

---

## 三、安全与边界约定

- **零密钥泄漏**：MCP 状态返回与对话输出中绝不包含 Cookie 原文、Token、API Key、本机私有绝对路径或原始服务日志。
- **零副作用**：执行本登录引导流程时，**不创建搜图任务、不写入 Eagle、不修改系统定时任务**。
- **不过度承诺**：不承诺“永久免登录”或“一次扫码永不过期”；Pixiv/微博/小红书在会话过期或风控时需重登，抖音官方 CLI 授权固定 24 小时过期。
