# macOS / Windows 安装包与 MCP

用户要求：将当前爬取工作台做成 macOS 和 Windows 安装包，并支持 MCP。

## 实施决定

沿用现有 Python / FastAPI 网页和官方 MCP SDK，不重写采集流程。安装包内置可重定位 CPython 3.12、平台原生依赖和前端资源；双击后由系统浏览器打开本机工作台。macOS 交付 Apple Silicon / Intel DMG，Windows 交付 x64 NSIS EXE，安装到当前用户目录，不要求管理员或预装 Python。

考虑过 PyInstaller 和 Electron：前者需要改造多个 Python 采集子进程，后者额外捆绑浏览器且仍需 Python；直接内置 Python 能保留经过验证的子进程接口。此选型为实施判断，不代表用户指定技术栈。

## 行为与边界

- 桌面入口在导入应用前配置用户可写目录：macOS `~/Library/Application Support/VisualReferenceHub`，Windows `%LOCALAPPDATA%/VisualReferenceHub`；源码启动保持既有行为。
- 修复花瓣和 Eagle 使用 POSIX `fcntl` 导致 Windows 无法导入的问题，维持跨进程独占锁、取消和超时语义。
- 每个用户数据目录一个服务，通过独占启动锁和本机发现文件复用；端口冲突时在 8766–8775 中选空闲端口。独立于现有源码服务，不迁移个人数据。
- 同一个官方 SDK 工具集提供 stdio 与 Streamable HTTP。`--mcp` 自动启动或复用桌面后端，stdout 专用于协议；本机 HTTP MCP 为 `/mcp/`。
- 安装后生成真实安装路径的 MCP JSON 配置；提供接入说明页。服务和 MCP 均只绑定 loopback。
- 安装包仅使用显式源码清单，不包含配置、Cookie、数据、采集图片、导出文件、虚拟环境或交接笔记。
- 打包脚本可重复运行，输出 SHA-256 和构建信息；macOS 本机运行及 MCP 握手实测，Windows 跨平台产物检查与 Windows CI 原生检查区分报告。
- 本轮不发布远端仓库，不改用户现有源码常驻服务，不自动调用付费模型或写 Eagle；不捆绑 Chrome / Eagle / Codex 登录。
- 无 Apple Developer / Windows 代码签名证书时交付未公证 / 未受信任签名安装包，说明首次打开方式。Windows 真机交互验收如无可用环境需明确保留。
