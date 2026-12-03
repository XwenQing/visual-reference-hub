# 本机常驻部署

适用于 macOS。使用用户级 LaunchAgent，登录后自动启动、进程退出后自动恢复，固定监听 `127.0.0.1:8766`。电脑关机或休眠时服务不能提供调用；退出登录后也不运行。Eagle 导入需要 Eagle 打开并载入目标素材库。

## 安装

在项目根目录准备 Python 3.12 环境并安装运行依赖：

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
mkdir -p data
./.venv/bin/python local_service.py install
```

安装时若已有前台服务占用 8766，会提示先停止它；不会终止无关程序。之后双击原「启动参考图工作台.command」会找到已运行的服务并打开网页，无需保持终端窗口。

已有模型配置和采集数据可直接复用，不必复制密钥和图片：

```bash
./.venv/bin/python local_service.py install --data '/absolute/path/to/existing/data' --config '/absolute/path/to/existing/config/ai.json'
```

这些路径保存在本机 LaunchAgent 中。服务读取 `REFERENCE_HUB_DATA` 和 `REFERENCE_HUB_CONFIG`；直接运行 CLI 时也可设置相同环境变量。安装文件不包含模型密钥，不会删除任务、图片或 Eagle 素材。

## 花瓣专用浏览器

花瓣的浏览器采集为实验支持，需要已安装 Google Chrome。双击项目中的「启动花瓣专用浏览器.command」，在专用窗口登录花瓣，然后回到工作台勾选花瓣开始搜集。搜集期间需保持该浏览器打开；工作台来源区会显示连接状态，点击工作台的刷新按钮可重新检查。

启动脚本固定监听本机 `127.0.0.1:9335`，使用独立持久资料目录 `~/.config/reference-hub/huaban-profile`，目录权限为仅当前用户访问。已有 9335 Chrome 调试会话时复用，不打开或操作已有标签页；其他程序占用端口时明确报错。新资料目录需要重新登录，不复制临时实验 profile 或日常 Chrome Cookie。搜索和下载使用同一登录态的隐藏后台页面，不显示采集标签页、不切换当前页面或激活窗口；结束后仅关闭自己创建的页面。可最小化专用窗口，但需保持 Chrome 运行。首次登录或验证时由用户打开专用窗口处理。

后台采集会按实际 Chrome 协议检查隐藏页面支持；浏览器过旧时任务显示 `background_unavailable` 并提示升级，不会改为打开前台页面。更新工作台后重启常驻服务即可启用这一行为，无需迁移现有登录态或重新安装 LaunchAgent。

新安装的常驻服务会在 LaunchAgent 中配置：

```text
HUABAN_BROWSER_CDP_PORT=9335
HUABAN_BROWSER_CONFIG_DIR=/Users/你的用户名/.config/reference-hub
```

如果从旧版常驻服务升级，需重新执行 `install` 更新 LaunchAgent 环境，继续传入原来的 `--data` 和 `--config` 路径；单独执行 `restart` 不会更新已注册的环境变量。等待正在运行的任务结束后执行，例如：

```bash
./.venv/bin/python local_service.py install --data '/absolute/path/to/existing/data' --config '/absolute/path/to/existing/config/ai.json'
```

直接在终端启动工作台或 CLI 时，设置相同端口即可启用桥接：

```bash
HUABAN_BROWSER_CDP_PORT=9335 HUABAN_BROWSER_CONFIG_DIR="$HOME/.config/reference-hub" ./.venv/bin/python app.py --port 8766
```

`GET /api/status` 中 `huaban_browser.enabled` 表示服务已启用桥接，`connected` 表示专用 Chrome 可连接，`page_open` 只表示存在花瓣页面；状态检查不会验证登录，`login_verified` 为 `false`。实际登录和搜索能力会在搜集时确认。浏览器关闭、登录失效或平台拦截时，工作台保留已取得的图片并显示花瓣错误；启用桥接后不会改用后台 HTTP 下载。常驻服务不会自动启动 Chrome，电脑重启后需再次双击专用浏览器启动脚本。

花瓣搜索遇到瞬时超时或网络故障最多重试一次，后续关键词出错会保留此前候选；登录、验证、限流和 HTTP 拒绝不重试。下载遭拦截或断开立即停止，连续两次同类超时/网络错误也停止，其他已勾选来源继续。持续受限时先按工作台提示检查专用浏览器或等待，再勾选其他来源补充；仅选择花瓣时不会静默改用其他平台。

## 使用与维护

| 入口 | 地址 |
| --- | --- |
| 工作台 | `http://127.0.0.1:8766/` |
| 服务状态 | `http://127.0.0.1:8766/api/status` |
| API 操作文档 | `http://127.0.0.1:8766/docs` |
| OpenAPI 定义 | `http://127.0.0.1:8766/openapi.json` |

```bash
./.venv/bin/python local_service.py status
./.venv/bin/python local_service.py restart
./.venv/bin/python local_service.py stop
./.venv/bin/python local_service.py start
./.venv/bin/python local_service.py uninstall
```

重启、停止和覆盖安装前会检查是否存在正在采集或入库的任务，有任务时拒绝中断。卸载只移除服务注册，保留配置与数据。`stop` 暂时停止，下一次登录仍会启动；永久关闭自动启动使用 `uninstall`。

日志目录是 `~/Library/Logs/VisualReferenceHub/`，服务注册文件是 `~/Library/LaunchAgents/local.visual-reference-hub.plist`。服务使用安装时的项目绝对路径和 Python 环境；移动项目或重建环境后需重新执行安装。

代码修改后需重启才能生效。更新前保留本机未提交更改，运行对应测试，等现有任务完成，再执行 `restart`；此版本没有自动拉取 GitHub 或静默替换代码。

其他 AI 软件接入见 [AI 调用说明](AI_INTEGRATION.md)。
