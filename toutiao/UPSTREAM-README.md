# toutiao-cli：今日头条存稿 CLI

只存草稿，绝不正式发布。纯 Python 标准库，Windows Python 3.12 可跑，
供部署到 `D:\toutiao-cli` 后台运行（与小黑盒 watcher 同模式）。

## 命令

```powershell
python tt_operator.py auth login        # 扫码登录，二维码图在 TT_HOME\login-qr.png，轮询至多180秒
python tt_operator.py auth status       # 只读验证登录态，报账号名
python tt_operator.py articles list --status draft --limit 20
python tt_operator.py draft list --limit 20
python tt_operator.py draft save --title "标题2-30字" --content-file post.md --cover cover.jpg --summary "摘要"
python tt_operator.py draft save --title "标题2-30字" --content-file post.md --cover cover.jpg --confirm
```

- `draft save` 无 `--confirm` 只 dry-run：打印 payload 摘要，不联网。
- 正文 Markdown 转 HTML；正文里本地图片（相对 md 文件目录）自动上传
  头条 CDN 并改写 img 标签，任一图失败整篇中止、不存残缺草稿。
- 正文外链图片直接拒绝（头条会整篇报 7115）。
- 存后回读草稿箱确认落盘，输出 `verified_in_draft_list`。

## 会话与安全

- `TT_HOME` 环境变量定会话目录，默认脚本同级 `tt-home`。
- cookie 只存 `TT_HOME\session.json`（Windows 上尝试 icacls 收紧 ACL），
  绝不打印到 stdout/stderr/日志；输出只报账号名。
- 主动忽略环境代理（urllib opener 挂 `ProxyHandler({})`），
  FlClash 等代理变量不会把请求带偏，流量走本机直连。
- 没有 publish 子命令；唯一写操作 payload 固定 `save=0`（草稿）。
  依据：xc-2000/toutiao-auto-publisher draft 模式 save=0、
  wechatsync 头条适配器 save:0 存草稿；AceDataCloud 脚本注释与之冲突，
  未采用。

## 错误分类

失败输出 JSON 到 stderr，`error_kind` 分：
`auth`（登录失效）、`challenge`（2222 可信浏览器校验/3001 文本验证码/
3002 滑块，疑似签名或风控）、`param`（参数/图片 7115）、
`network`、`server`、`local`（本地文件/标题问题）。不静默重试。

## 已知未验证点（需真实账号首测）

1. **签名是否必需**：本实现无签名直发（不生成 `_signature`、不走
   Chrome bridge）。xc 默认走 Chrome bridge 加安全参数、备选
   acrawler_signer 生成签名；若首测报 challenge(2222)，需补签名路径。
2. **图片接口选型**：统一用 Ace 的
   `/mp/agw/article_material/photo/upload_picture/?type=json`
   （字段 `upfile`，返回 web_url/web_uri），正文与封面共用；
   封面 `pgc_feed_covers` 的 url/uri 映射未经真实验证。
   xc 的 `/spice/image` 为备选。
3. **article_ad_type**：从 `/mp/agw/article/new` 返回值取，缺省 3；
   0 粉新号实际取值与收益开关关系未验证。
4. 扫码登录端点与状态码按 xc 实现，未用真实账号跑过。

## 自测

```powershell
python test_tt_operator.py   # 全 mock，不联网
```
