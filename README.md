# cn-draft-tools

把文章自动存进**小黑盒、今日头条、微信公众号**三个平台草稿箱的本地工具集。
设计原则只有一条：**只存草稿，绝不发布**。发布永远由账号主人自己在后台点。

全部工具跑在你自己的 Windows 电脑上，走你家宽带，不开任何端口，
登录态只存在本机。云端/agent 侧只需要往一个任务文件夹里投 JSON 文件，
就能让本机后台把稿子存进对应平台的草稿箱——很适合给 AI agent 当「存稿手」。

## 架构

```
你的 agent / 脚本                     你的 Windows 电脑（后台无窗口）
─────────────────                    ──────────────────────────────
写好文章 + 配图  ──文件──▶  D:\xiaoheihe-cli\incoming\   （小黑盒稿件）
                            D:\toutiao-cli\incoming\      （头条稿件）
                            D:\wechat-cli\incoming\       （公众号 .md + 图片）
投任务 JSON      ──文件──▶  D:\xiaoheihe-cli\jobs\*.json
                                        │
                                  watcher.py 值守
                                  （每 2 秒扫一遍任务文件夹）
                                        │ 白名单分发
                    ┌───────────────────┼───────────────────┐
                    ▼                   ▼                   ▼
              xhh_operator        tt_operator.py     wechat-article.ts
              （小黑盒 CLI）       （今日头条）        （微信公众号，bun）
                    │                   │                   │
                    ▼                   ▼                   ▼
              小黑盒草稿箱        今日头条草稿箱        公众号草稿箱
                                        │
              结果 JSON ◀──文件──  jobs\done\<任务名>.result.json
```

没有服务器、没有远程端口、没有账号密码外传。值守只执行白名单内的三个
本地工具，任务文件里写什么命令都跑不了任意 shell（公众号分支参数校验最严：
只接受 `--markdown <incoming 下的 .md>`，其余参数全部固定拼装）。

## 目录

| 目录 | 内容 | 来源 |
|---|---|---|
| `watcher/` | 后台值守程序 `watcher.py`：扫任务文件夹、白名单分发、写结果文件 | 本项目原创 |
| `xiaoheihe/` | 小黑盒 CLI：扫码登录、存草稿（默认草稿，`--publish` 才发布）、改稿、查询 | 基于 [AaronZ345/xiaoheihe-cli](https://github.com/AaronZ345/xiaoheihe-cli)（MIT）本地修改，见 `xiaoheihe/PATCH-NOTES.md` |
| `toutiao/` | 今日头条存稿 CLI `tt_operator.py`：纯 Python 标准库，无发布命令，payload 固定 `save=0` | 本项目原创（思路参考社区实现，见文件头注释） |
| `wechat/` | 公众号存稿：`baoyu-post-to-wechat`（浏览器法存草稿）+ `baoyu-markdown-to-html`（Markdown 排版） | 基于 [JimLiu/baoyu-skills](https://github.com/JimLiu/baoyu-skills)（MIT）本地修改，补丁见 `wechat/README.md` |
| `md-publish/` | 配图辅助：解析 `<!-- IMG: ... -->` 配图备注、Wikimedia Commons 真实图片检索下载、playwright-cli 高清截图包装 | 本项目原创 |

## 环境要求

- Windows 10/11（值守与三套工具均在 Windows 实测；小黑盒/头条 CLI 本身跨平台）
- Python 3.11+（小黑盒、头条、值守）
- [bun](https://bun.sh)（公众号脚本运行时，单文件 exe 放 `D:\wechat-cli\bun.exe` 或装进 PATH）
- Microsoft Edge 或 Chrome（头条离屏桥、公众号浏览器法存稿）
- 各平台账号（扫码登录一次，登录态存本机）

## 部署

约定目录（值守里写死了这三个路径，改路径需同步改 `watcher.py`）：

```
D:\xiaoheihe-cli\    ← xiaoheihe/ 全部内容 + watcher/watcher.py
D:\toutiao-cli\      ← toutiao/ 全部内容
D:\wechat-cli\       ← wechat/baoyu-post-to-wechat/ + bun.exe + chrome-profile/ + incoming/
```

1. **小黑盒**：在 `D:\xiaoheihe-cli` 建 venv 装依赖
   （`python -m venv .venv && .venv\Scripts\pip install -e .`，或按上游 README 用 uv）。
   扫码登录：`.venv\Scripts\python -m xhh_operator login`（或 `login --browser`）。
   会话存在 `XHH_OPERATOR_HOME`（默认工具目录下 `xhh-home`）。
2. **今日头条**：纯标准库不用装依赖。扫码登录：
   `python D:\toutiao-cli\tt_operator.py auth login`，二维码图片生成在
   `tt-home\login-qr.png`，用今日头条 App 扫。会话存 `tt-home\session.json`。
   `acrawler_signer.mjs` 需要 Node + `npm install`（jsdom）时才用，默认浏览器桥路径不需要。
3. **微信公众号**：把 `bun.exe` 放 `D:\wechat-cli\`，在
   `D:\wechat-cli\baoyu-post-to-wechat\scripts` 里跑 `bun install` 装依赖。
   首次登录需要开窗扫码：设环境变量 `WECHAT_BROWSER_HEADED=1` 后手动跑一次
   `bun.exe scripts\wechat-article.ts --markdown 任意测试.md --theme simple --color blue --profile D:\wechat-cli\chrome-profile`
   （不带 `--submit` 只填充不保存），在弹出的 Edge 窗口里扫码登录公众号后台，
   登录态留在 `chrome-profile`。之后存稿默认无窗口（headless）后台跑。
   主题/颜色等偏好可写 `%USERPROFILE%\.baoyu-skills\baoyu-post-to-wechat\EXTEND.md`
   （`default_theme: simple`、`default_color: blue`、`chrome_profile_path: D:\wechat-cli\chrome-profile`）。
4. **值守**：`pythonw D:\xiaoheihe-cli\watcher.py` 无窗口常驻（单实例锁防重复启动）。
   开机自启：在注册表 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`
   加一项指向上面这条命令即可。日志在 `D:\xiaoheihe-cli\watcher.log`。

## 怎么投任务

任务文件放 `D:\xiaoheihe-cli\jobs\`，**先写 `.txt` 再改名 `.json`**，
防止值守读到写一半的文件。结果写到 `jobs\done\<任务名>.result.json`
（含 `exit_code` / `stdout` / `stderr`），原任务文件移到 `jobs\done\<任务名>.job.json`。

小黑盒（`tool` 省略或 `"xiaoheihe"`，args 是 xhh_operator 参数，默认存草稿）：

```json
{"args": ["auth", "status"]}
{"args": ["post", "create", "--title", "标题", "--file", "D:\\xiaoheihe-cli\\incoming\\post.md", "--image", "D:\\xiaoheihe-cli\\incoming\\01.png"]}
```

> 注意：不要传 `--publish`。值守不拦这个参数，拦不拦在投任务的一方——
> 本项目的用法是永远不传。介意的话自己在 watcher 里加黑名单。

今日头条（无 `--confirm` 只 dry-run 不联网存稿）：

```json
{"tool": "toutiao", "args": ["auth", "status"]}
{"tool": "toutiao", "args": ["draft", "save", "--title", "标题2到30字", "--content-file", "D:\\toutiao-cli\\incoming\\post.md", "--cover", "D:\\toutiao-cli\\incoming\\cover.jpg", "--confirm"]}
```

微信公众号（参数被值守锁死，只能指定 incoming 下的 .md；
主题 simple、蓝色、无窗口、保存草稿全部固定）：

```json
{"tool": "wechat", "args": ["--markdown", "D:\\wechat-cli\\incoming\\2026-01-01-标题\\article.md"]}
```

公众号文章约定：图片放 .md 同目录用相对路径引用；封面图另存为同目录
`cover.png`（或 frontmatter 写 `cover: 文件名`），没放封面时自动用正文
第一张横图，一张横图都没有会报错、不存无封面稿。

## 配图工作流（md-publish/）

文章里用 HTML 注释写配图备注，agent 逐个处理、只用真实图片：

```markdown
<!-- IMG: 产品界面 | 官网首页主视觉 | https://example.com -->
<!-- IMG: 历史人物 | 苏轼画像 |  -->
```

- `python md-publish/img_notes.py article.md` — 解析全部 IMG 备注（JSON 输出）
- `python md-publish/wikimedia.py search "Su Shi portrait"` — 从 Wikimedia
  Commons 官方 API 检索真实图片（带来源页链接与许可）；`download` 下载原图
- `md-publish/screenshot.sh` — playwright-cli 高清截图包装
  （`npm i -g @playwright/cli@latest` 后用 `--hires` 截官网/GitHub/论文/X 原帖）

找不到合适的真实图就空着并汇报缺哪张，**不用 AI 生图凑数**——这是本项目
工作流的硬规矩，工具层面也只提供真实图来源。

## 安全说明

- **登录态只留本机**：小黑盒 `xhh-home/`、头条 `tt-home/`、公众号
  `chrome-profile/` 都不进仓库（`.gitignore` 已排除），换机器重新扫码即可。
- **不开端口**：值守只扫本地文件夹；小黑盒 CLI 自带 REST/MCP 服务不在本
  项目的存稿链路里，不启动就不存在。
- **白名单**：值守只跑三个写死的本地工具；公众号分支参数全锁死。
  小黑盒/头条分支透传 args，投任务的一方要自律（不传 `--publish` 等）。
- **出口走本机网络**：值守会清掉 proxy 环境变量，请求走本机直连，
  避免代理把账号流量带到机房 IP 触发风控。电脑关机时任务就等着，不会改走云端。
- 平台接口都是非官方的，签名/页面结构随时可能被平台轮换失效，
  工具会报错而不是硬闯；碰到验证码/风控提示停手，账号安全优先。
  使用后果自负，请遵守各平台规则，不要高频批量操作。

## 常见问题

- **公众号存稿报 `Chrome debug port not ready`**：专用 profile 的 Edge
  被手动打开占着。关掉那个窗口再存。
- **登录过期**：各平台重新扫码一次（小黑盒 `login`、头条 `auth login`、
  公众号设 `WECHAT_BROWSER_HEADED=1` 开窗扫码）。
- **头条存稿被拒 7050**：直发 HTTP 被平台传输层拦截，默认已改离屏 Edge
  浏览器桥；`--direct`/`--no-sign` 只是排查开关，日常不要加。
- **任务没反应**：看 `watcher.log`；确认值守在跑（单实例锁，重复启动会自己退出）、
  任务文件是 `.json` 后缀且 JSON 合法、电脑没关机。
- **结果文件 exit_code 非 0**：`stderr` 里有结构化错误分类，按提示处理，
  不要盲目重投同一稿（先去草稿箱确认到底存没存进去，防重复草稿）。

## 许可证与致谢

- 本项目原创部分（watcher、toutiao、md-publish 及各 README）：MIT，见 `LICENSE`。
- `xiaoheihe/` 基于 [AaronZ345/xiaoheihe-cli](https://github.com/AaronZ345/xiaoheihe-cli)
  （MIT，Copyright © 2025 Li Fangyu），许可证见 `xiaoheihe/LICENSE`，
  本地改动见 `xiaoheihe/PATCH-NOTES.md`。
- `wechat/` 基于 [JimLiu/baoyu-skills](https://github.com/JimLiu/baoyu-skills)
  （MIT，Copyright © 2026 Jim Liu），许可证见 `wechat/LICENSE-baoyu-skills`，
  本地补丁见 `wechat/README.md`。
- 头条实现思路参考社区项目，细节见 `toutiao/tt_operator.py` 文件头注释。
