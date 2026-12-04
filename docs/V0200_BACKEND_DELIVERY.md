# v0.20.0 后端候选交付（版本保留 0.19.2）

日期：2026-12-04。供主负责人独立审阅；本报告不代表前端、安装包或用户最终验收。

已实现六平台统一能力表及 GET capabilities、小红书异步安装与托管进程管理及四个路由、七个 loopback HTTP MCP 工具、两端测速与校验安装引导器、显式支持链接和登录会话边界说明。桌面构建 STAGE_DIRS 已包含 art_collector，无需修改构建入口。版本未升级；无提交、推送、依赖安装或外网访问；未修改 static 或 tests/test_art_collector_integration.py（工作树中这些文件的并行变更属于前端工作）。

文件清单：

- `art_collector/platform_auth.py`
- `art_collector/xhs_service.py`（新增）
- `art_collector_routes.py`
- `reference_mcp.py`
- `scripts/bootstrap.ps1`（新增；含 UTF-8 BOM，兼容 Windows PowerShell 5.1 中文）
- `scripts/bootstrap.sh`（新增；可执行）
- `scripts/smoke_desktop.py`（断言新增七工具）
- `极速一键安装_Windows.bat`（新增）
- `极速一键安装_macOS.command`（新增；可执行）
- `skills/visual-reference-hub/SKILL.md`
- `README.md`
- `docs/USER_GUIDE_CODEX.md`
- `tests/test_v0200_backend.py`（新增；41 项）
- `tests/test_reference_mcp.py`（更新固定工具名单）
- `docs/V0200_BACKEND_DELIVERY.md`（本报告）

执行并通过：

```bash
NO_PROXY="" no_proxy="" .venv/bin/python -m pytest tests/test_v0200_backend.py tests/test_reference_mcp.py tests/test_windows_and_codex_onboarding.py tests/test_v0191_step2.py tests/test_v0191_step3.py tests/test_v0192_windows_field_fixes.py -q
# 388 passed, 1 warning in 5.63s

NO_PROXY="" no_proxy="" .venv/bin/python -m pytest tests/test_desktop_packaging.py -q
# 5 passed in 0.23s

bash -n scripts/bootstrap.sh 极速一键安装_macOS.command
.venv/bin/python -m py_compile art_collector/xhs_service.py reference_mcp.py art_collector/platform_auth.py art_collector_routes.py scripts/smoke_desktop.py
```

范围内 diff 空白检查通过。唯一警告来自现有 Starlette/httpx TestClient 弃用提示。新测试使用合成数据、模拟 HTTP 和进程；macOS 引导器校验失败测试用假下载器，确认校验失败不会挂载或安装，不访问外网。

未完成的运行验收与边界：

- 桌面 smoke 已用临时目录、新源码、既有内置 macOS arm64 Python 发起，但无法完成。当前沙箱对 127.0.0.1:8766、8775 和随机端口 bind 均返回 PermissionError / EPERM。旧启动器将该错误显示为端口均被占用；不是此次确认真实存在十个占用服务。未修改安全配置、未停止用户现有服务。需在允许本机监听的正常终端重跑 `scripts/smoke_desktop.py --payload <含新源码的桌面负载> --report <报告路径>`，并使用该负载的内置 Python。
- 本轮没有 Windows PowerShell 可执行环境；PowerShell 为契约检查，尚待 Windows 真机运行。没有下载、执行任何真实第三方安装程序，也未重新构建 exe/dmg。GitHub 最新发布资产、公共镜像可达性、小红书当前 CLI 参数与真实登录均待联网运行验证。
- 小红书安装目录、日志、下载缓存及会话路径限定在应用数据 services/xiaohongshu；使用其规范状态探针，不读取凭据。安装失败保留原二进制。单实例后台安装线程；不自动注册系统启动项。停止仅使用当前进程持有的 Popen 句柄，不根据遗留 PID 文件杀进程。工作台重启前应停止托管服务；重启后已有服务不会被自动接管。
- 引导器使用同一发布标签的 SHA256SUMS.txt，缺失、重复、错误校验记录均中止；镜像提供的校验清单用于一致性验证，不构成独立发布签名认证。初次一行命令下载脚本仍依赖 raw.githubusercontent.com，受阻时可手动下载离线包或源码引导器。
- 登录需本人完成扫码或平台验证；MCP 返回固定安全状态，不输出二维码、Cookie、令牌、原始日志或私有二进制路径。小红书服务安装启动并不等于已扫码登录。
