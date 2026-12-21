# toutiao — 今日头条存稿 CLI

`tt_operator.py`：纯 Python 标准库（Windows Python 3.12 实测），
**没有 publish 子命令**，唯一写操作是 `draft save` 且 payload 固定
`save=0`（草稿）。无 `--confirm` 只 dry-run，不联网。

```powershell
python tt_operator.py auth login        # 扫码登录，二维码图在 tt-home\login-qr.png
python tt_operator.py auth status       # 只读验证登录态
python tt_operator.py draft list --limit 20
python tt_operator.py draft save --title "标题2到30字" --content-file post.md --cover cover.jpg          # dry-run
python tt_operator.py draft save --title "标题2到30字" --content-file post.md --cover cover.jpg --confirm  # 真存草稿
```

要点：

- 正文 Markdown 转 HTML；本地图片（相对 .md 目录）自动上传头条 CDN 并
  改写 img 标签，任一图失败整篇中止、不存残缺草稿；外链图片直接拒绝。
- 存后回读草稿箱确认落盘，输出 `verified_in_draft_list`。
- 直发 HTTP 实测被平台以 7050 拒绝，默认走离屏 Edge 浏览器桥
  （注入本地会话、在页面上下文发请求）；`--direct` / `--no-sign` 仅排查用。
- 会话 cookie 只存 `tt-home\session.json`（`TT_HOME` 可改目录），
  不打印到 stdout/stderr/日志。主动忽略环境代理，走本机直连。
- `acrawler_signer.mjs` 是可选签名器（需 Node + jsdom），默认路径不用。
- 另有 `articles list`、`profile show` 等只读命令；`profile update`
  能改账号资料，日常存稿链路不要调用。

更细的说明见 `UPSTREAM-README.md`（部署时期的原始说明，部分「未验证点」
现已实测跑通：浏览器桥存稿、封面与正文图上传、回读确认）。
