# 桌面安装包验证记录

日期：2026-11-05，Asia/Shanghai。版本：0.12.0（桌面安装包）。

## 交付物

| 安装包 | 大小 | 构建和运行验证 |
| --- | ---: | --- |
| `ReferenceDesk-0.12.0-macos-arm64.dmg` | 65,485,229 字节 | 本机 Apple Silicon 实际运行通过 |
| `ReferenceDesk-0.12.0-macos-x64.dmg` | 73,147,451 字节 | Apple Silicon 上通过 Rosetta 执行 x86_64 运行时；未使用 Intel 实体机 |
| `ReferenceDesk-0.12.0-windows-x64-setup.exe` | 29,657,724 字节 | NSIS 编译、负载和 x64 二进制检查通过；尚无 Windows 原生运行验证 |

产物位于仓库 `dist/`，各有 `.sha256`、`.build-info.json`，集中清单为 `release-manifest.json`。三个目标的源码快照 SHA-256 均为 `17d9872989115c578eef188a5eb40e18bcf9dfdc5ff12e5f5f4c3323426268d7`。

## 已执行检查

- `./.venv/bin/python -m pytest tests -q`：**1505 passed，3项既有 warning**；修改前基线1478通过。Python/JavaScript语法及 `git diff --check` 通过。
- 两个最终 DMG 实际挂载，再复制到带中文和空格的安装路径，脱离源码虚拟环境、使用内置 Python、干净 PATH 和临时用户资料目录执行 `scripts/smoke_desktop.py`。
- 两个并发 stdio 冷启动客户端复用同一后台实例；stdio 与 Streamable HTTP 均实际初始化、列出17工具、调用只读 `list_jobs`，结果0个任务。后台在客户端关闭后继续可用。
- 实测本机页面、静态资源、MCP配置下载、恶意Host/Origin拒绝、Pillow原生扩展、上海时区、跨平台锁、Eagle状态文件、Pinterest子进程JSON通信和 `python -m gallery_dl`。
- macOS `.app` 通过系统 LaunchServices 启动，正确输出当前安装路径配置。临时签名在运行前后均通过 `codesign --verify --deep --strict`。所有安装入口禁止在应用资源中写Python字节码，避免破坏签名。
- 桌面1440×1000、移动390×844实际浏览器验证：主页→MCP接入→下载JSON→返回→停止服务，页面错误0、横向溢出0；移动页标题完整显示。Browser插件未提供，CUA初始化两次超时，使用已存在的bundled Playwright，无新增浏览器依赖。
- Windows实际负载中的 `python.exe`、`pythonw.exe`、`python312.dll` 均检查为 x86-64 PE；包含平台专用wheel、pywin32、时区和VC运行库。NSIS自解压安装程序本身是通用32位引导程序，安装64位Python负载。
- 负载源码与静态资源逐文件核对显式白名单和构建哈希，不含个人配置、Cookie、图片、数据、导出或交接笔记。
- 模型推理请求0、Eagle写入0。保留原有源码常驻服务及数据；未提交、推送或发布仓库。

## 回归与审查

独立只读审查无未决Critical/Important问题。两项重要问题已修复：

1. 后台退出时由其stdio父进程回收，避免POSIX僵尸导致停止误判；真实长连接回归先失败后通过。
2. Windows升级/卸载先正常停止后台，再尝试独占写入打开Python DLL。未断开的MCP客户端或其他资料目录实例仍占用运行时时，在修改安装文件前中止并提示退出。已通过NSIS编译；此分支仍需Windows原生运行验证。

另修复源码虚拟环境Python软链接被解析到基础解释器、移动标题挤压及Python字节码破坏macOS资源签名。

## 验证边界与待办

- **Windows未进行真机安装、启动、升级、卸载或MCP调用验收。** 已提供手动触发的 `.github/workflows/desktop-installers.yml`，可在Windows和两个Mac架构原生runner上安装最终产物并执行同一smoke；本轮未推送或运行该工作流。
- Intel版当前是Rosetta运行验证，不能等同于Intel硬件验收。
- macOS为临时签名，未Apple Developer公证；Windows没有代码签名证书。首次打开说明见 [安装与MCP说明](DESKTOP_INSTALLATION.md)。
- 采集平台在线可用性、真实登录和模型/Eagle写入不在本轮安装验证中重新执行。
- 两项次要改进保留：macOS从Finder启动失败时仅写stderr，尚无原生错误对话框；Windows升级覆盖现有负载，旧依赖已废弃文件可能留存。首次安装不受影响。

## 证据与复现

- `dist/macos-arm64-runtime-verification.json`、`dist/macos-x64-runtime-verification.json`。
- `build/desktop-tests-final.log`、`build/qa/ui-results.json`、`build/qa/*png`、`build/qa/launchservices-config.json`。
- `build/build-*-final.log`、各目标 `build/desktop/*/payload/build-info.json`。
- 构建脚本 `scripts/build_desktop.py`；运行验证 `scripts/smoke_desktop.py`。macOS运行验证时也给外层Python添加 `-B`，随后再次检查签名。
- Python运行时归档来自官方 [python-build-standalone 20260807](https://github.com/astral-sh/python-build-standalone/releases/tag/20260807)，校验值核对官方 [SHA256SUMS](https://github.com/astral-sh/python-build-standalone/releases/download/20260807/SHA256SUMS)。平台依赖完整哈希锁位于 `desktop_installers/requirements-*.txt`；Intel依赖锁选择仍提供对应二进制wheel的cryptography48.0.1。
