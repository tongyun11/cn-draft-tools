# wechat — 微信公众号存稿

基于 [JimLiu/baoyu-skills](https://github.com/JimLiu/baoyu-skills)（MIT，
许可证见 `LICENSE-baoyu-skills`）的两个技能本地修改版：

- `baoyu-post-to-wechat/` — 公众号存稿。浏览器法（`scripts/wechat-article.ts`）：
  Markdown 内部排版 → 粘贴进公众号编辑器 → 逐张替换图片占位 → 保存草稿。
  `--submit` 是「保存草稿」，没有群发/发布调用。另有 API 法
  （`scripts/wechat-api.ts`，走 `draft/add`，需 AppID/AppSecret + IP 白名单）。
- `baoyu-markdown-to-html/` — Markdown 转公众号兼容的带样式 HTML（预览/核查用；
  存稿时不要预先转，存稿脚本内部转换）。

## 本地补丁（相对上游）

1. **bun 直调**：上游子进程硬编码 `npx -y bun`，部分环境跑不通，
   改为直调本地 `bun`（`wechat-api.ts` / `wechat-article.ts` / `check-permissions.ts`）。
2. **默认无窗口**：`cdp.ts` 默认 headless，存完关浏览器释放 profile；
   只有设 `WECHAT_BROWSER_HEADED=1` 才开窗（首次扫码登录用）。
3. **尊重 `--submit`**：上游不带 `--submit` 也会存草稿，改为不带只填充不保存。
4. **封面自动设置**：存稿前自动设封面。来源优先级：`--cover` 参数 →
   frontmatter `cover:` → .md 同目录 `cover.png/jpg/jpeg/webp/gif` →
   正文第一张横图。走编辑器「从图片库选择 → 上传文件 → 下一步 → 编辑封面确认」，
   全程 headless；找不到封面或任一步失败直接报错、不存无封面稿。
   （裁剪弹窗比视口高，确认按钮点击前需 scrollIntoView，补丁已处理。）

上游更新后重装需重打以上补丁。

## 部署要点

- `bun.exe` 放 `D:\wechat-cli\`，`baoyu-post-to-wechat/` 放 `D:\wechat-cli\` 下，
  在 `scripts/` 里 `bun install`。
- 专用浏览器 profile：`D:\wechat-cli\chrome-profile`，首次开窗扫码登录后
  登录态留在这里；平时别手动打开这个 profile 占着，否则存稿报
  `Chrome debug port not ready`。
- 偏好写 `%USERPROFILE%\.baoyu-skills\baoyu-post-to-wechat\EXTEND.md`：
  `default_theme: simple`、`default_color: blue`、
  `default_publish_method: browser`、`chrome_profile_path: D:\wechat-cli\chrome-profile`。
- 经 watcher 投任务时参数被锁死（见仓库根 README），主题固定 simple+blue。
