# 参考图工作台安装版

内置 Python、采集依赖、网页和官方 MCP SDK，不需要预装 Python、Node 或运行开发命令。界面在系统默认浏览器打开，服务只允许本机访问。

## macOS

需要 macOS 13 或更新版本。Apple Silicon（M1/M2/M3/M4 等）选择 `macos-arm64.dmg`，Intel 选择 `macos-x64.dmg`。打开 DMG，将「参考图工作台.app」拖到 Applications，然后从应用程序打开。

当前分发为临时签名，未使用 Apple Developer 证书公证。若系统阻止首次打开，在「系统设置 → 隐私与安全性」核对应用后选择「仍要打开」。更新前从工作台顶部「MCP 接入」停止服务，再替换应用。

用户资料目录：`~/Library/Application Support/VisualReferenceHub`。

## Windows

适用于 64 位 Windows 10/11。运行 `windows-x64-setup.exe`，按安装向导完成；默认装入当前用户的 `%LOCALAPPDATA%\Programs\VisualReferenceHub`，不需要管理员权限。通过桌面或开始菜单「参考图工作台」启动。

当前安装程序没有 Windows 代码签名证书。若出现 SmartScreen 提示，核对来源和 SHA-256 后可通过「更多信息」继续。

用户资料目录：`%LOCALAPPDATA%\VisualReferenceHub`。升级和卸载前先断开 AI 软件中的 MCP 连接；安装程序会正常停止工作台，有任务运行时需要先停止任务并等待结束。仍有程序占用内置 Python 时会提示退出后重试，不会删除用户配置和图片。

## 首次使用

启动后，在页面「配置模型 API」填写自己的接口、密钥和模型；也可选择「不使用模型」。Eagle 集成功能需要另行安装并打开 Eagle。本机 Codex 模式需要另行安装 Codex CLI 并登录。安装包不包含个人密钥、登录状态或此前采集图片，也不会自动复制旧源码版本的数据。

花瓣来源需要 Google Chrome。开始菜单的「花瓣专用浏览器」或 MCP 接入页可启动独立浏览器资料目录；首次在该窗口登录并完成平台要求的验证，采集时保持浏览器开启。Chrome、Eagle 和 Codex 不随安装包分发。

## MCP 接入

打开工作台顶部「MCP 接入」，查看本机实际连接地址或下载 stdio JSON 配置。Windows 开始菜单也有「MCP 接入」快捷方式。

- **stdio**：将页面生成的 `mcpServers.visual-reference-hub` 配置合并到 AI 客户端的 MCP 配置。命令使用安装包中的 Python 和 `desktop.py --mcp`，会自动启动或复用服务，不需要手动打开网页。安装路径含中文或空格仍使用独立参数。
- **Streamable HTTP**：在支持该传输的本机客户端填写页面上的地址，例如 `http://127.0.0.1:8767/mcp/`。需要先启动工作台；端口可能因占用在 8766–8775 中变化，变化后更新客户端地址。

配置文件保存在用户资料目录下的 `mcp.json`；启动时根据当前安装位置刷新。工具名称和参数沿用已有工作台，例如 `get_status`、`search_references`、`visual_search_references`、`list_jobs`、`get_job`、`search_eagle_items` 和 Eagle 导入工具。

搜索与模型调用、Eagle 入库行为沿用现有工具参数。只搜集而不调用模型/导入时，显式传 `ai_mode="none"`、`eagle_import=false`。

## 退出与排查

关闭浏览器不会停止后台采集。在「MCP 接入」页点击「停止工作台」正常退出；有任务时先停止任务并等待结束。重新打开应用即可再次启动。不会安装开机或登录启动项。

启动日志在用户资料目录下的 `desktop.log`。旧源码服务占用 8766 时安装版会选择其他端口，两个版本的配置与图片各自保留。

## 构建与验证

开发者安装 uv，使用 `scripts/build_desktop.py --target macos-arm64`、`--target macos-x64` 或 `--target windows-x64 --makensis PATH`。依赖锁及运行时校验值位于 `desktop_installers/`；输出在 `dist/`。DMG 需要在 macOS 构建；NSIS 可从 Windows、macOS 或 Linux 构建。

每个产物附带 `.sha256` 和构建信息。构建成功、二进制架构检查和本机运行验证是不同结果；Windows 与 Intel Mac 的原生运行状态以对应发布验证记录为准。第三方 Python 运行时及依赖的许可证保留在包内的运行时和各 `dist-info` 目录。
