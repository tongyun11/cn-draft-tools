# 本地补丁说明（2026-12-12）

基于 AaronZ345/xiaoheihe-cli（MIT）本地修改，原作者最后更新 2026-10-22，其 `_rnd` 15 版签名已被小黑盒平台轮换失效（写操作报「发布功能暂不可用」）。

## 改了什么

1. `xhh_operator/signing.py`：新增 RND16 签名。从现行网页端主包 JS 逆出：AES-GCM 加密 JSON `[time_str, nonce, pathname]`（pathname 带尾斜杠），12 字节随机 IV，additionalData 为 `heybox-rnd:v16`，tag 128 位，密钥为前端 JS 内置常量（已写在 signing.py 里），输出 base64url(iv‖密文+tag) 去 padding，`_rnd="16:"+结果`。nonce 须为 32 位大写十六进制（现有 signed_params 的 MD5 大写满足）。`workshop_params(params, path=None)`：传 path 用 16 版，不传回退 15 版。
2. `xhh_operator/http.py`：请求时把 path 传给签名函数。
3. `pyproject.toml`：新增依赖 `cryptography>=42`。

## 实测通过（2026-12-12，真实账号）

- 私有草稿 创建 → 改稿（draft=1，网页编辑器做不到）→ 删除，全通，accepted+verified。
- 改已发布文章（原地更新，数据保留）、改已存草稿。
- 图片走 COS 上传链正常。
- 游戏卡是正文 html 块内联元素：`<img class="mention-game" data-gameid="{Steam appid}" data-type="game_card"/>`，自构造表单可插卡；正文图 `<img class="lazy" data-original data-width data-height>` + img 元信息块。h2/h3/blockquote/锚文本链接回读保留（服务器给锚加 target=_blank）。
- 注意：edit 是整表替换，不带 community/hashtag 会清掉话题；改带卡文章须自构造表单原样保留卡片块、topics、hashtags，不能直接用其 post edit。
- 封面是表单 `thumb` 字段，服务器接受并落盘，但封面入口本是创作计划专属，是否使用自行判断。

## 使用注意

- 登录：`xiaoheihe-cli login --browser` 扫码；会话存本地（0700/0600），本包不含任何账号凭据。
- 环境变量 `NO_PROXY` 里若有 IPv6 条目，httpx 会报错，运行前清空 `NO_PROXY= no_proxy=`。
- 无直连出口的环境需走代理（读环境变量里的 http_proxy/https_proxy）。
- 风控：请求串行带间隔，搜索等接口频繁调用会弹验证码；碰到验证码停手，不要硬闯。账号安全优先。
