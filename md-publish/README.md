# md-publish — 配图辅助

给「.md 文章 + IMG 配图备注」工作流用的三个小工具，只找真实图片，
不用 AI 生图。

文章里这样写备注：

```markdown
<!-- IMG: 配图类型 | 画面内容要求 | 参考链接 -->
```

## img_notes.py

解析文章里全部 IMG 备注，按出场顺序 JSON 输出（类型/要求/链接/行号）：

```bash
python img_notes.py article.md
```

## wikimedia.py

从 Wikimedia Commons 官方 API 检索、下载真实图片，输出带来源页链接与许可，
方便汇报时注明出处：

```bash
python wikimedia.py search "Su Shi portrait" --limit 8
python wikimedia.py download "File:Zhao Mengfu, Former Ode on the Red Cliff and Portrait of Su Dongpo, National Palace Museum.jpg" 01_sushi.jpg
```

只返回 JPEG/PNG。历史人物、史料、实拍场景优先走这里（多为公版/CC 许可）。

## screenshot.sh

微软官方 [playwright-cli](https://github.com/microsoft/playwright-cli)
的高清截图包装，截官网、GitHub、产品界面、论文、X 原帖：

```bash
npm i -g @playwright/cli@latest
playwright-cli install-browser chromium

./screenshot.sh -s=shot open https://example.com
./screenshot.sh -s=shot screenshot --hires --filename 01_page.png
./screenshot.sh -s=shot close
```

环境变量：`PLAYWRIGHT_CLI` 指定二进制路径；`PW_CONFIG` 指定
playwright-cli 配置 JSON（视口、deviceScaleFactor、executablePath、代理等）。
截图后裁掉弹窗与多余空白，逐张打开看过再用；图片按出场顺序
`01_xxx.png`、`02_xxx.png` 编号替换进文章，封面选最合适的一张横图。
