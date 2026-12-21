# watcher — 后台值守

`watcher.py` 是整套工具的中枢：无窗口常驻，每 2 秒扫一遍
`D:\xiaoheihe-cli\jobs\*.json`，按任务里的 `tool` 字段白名单分发到三个
本地工具，执行完把结果写到 `jobs\done\<任务名>.result.json`。

- `tool` 省略 / `"xiaoheihe"` → `D:\xiaoheihe-cli\.venv` 的 Python 跑 `-m xhh_operator`
- `tool: "toutiao"` → 同一 Python 跑 `D:\toutiao-cli\tt_operator.py`
- `tool: "wechat"` → `D:\wechat-cli\bun.exe` 跑 `wechat-article.ts`，
  参数锁死：只接受 `--markdown <D:\wechat-cli\incoming 下的 .md>`，
  主题/颜色/profile/`--submit`（保存草稿）全部固定拼装

安全细节：

- 单实例锁（`watcher.lock`），重复启动自动退出；pid 写 `watcher.pid`
- 清掉全部 proxy 环境变量，请求走本机直连
- args 必须是字符串列表、首参是纯子命令名（公众号分支除外，单独校验）、
  不许含 NUL/换行；timeout 默认 900 秒、上限 3600
- 子进程 `CREATE_NO_WINDOW`，不弹窗口、不抢焦点
- 日志 `watcher.log`（在 `D:\xiaoheihe-cli\` 下）

部署：把 `watcher.py` 放 `D:\xiaoheihe-cli\`，
`pythonw D:\xiaoheihe-cli\watcher.py` 启动；开机自启加注册表 Run 项。
路径写死为 `D:\xiaoheihe-cli` / `D:\toutiao-cli` / `D:\wechat-cli`，
改目录需同步改源码里的常量。

任务 JSON 格式与示例见仓库根 README。
