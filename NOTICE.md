# 第三方来源与署名

- 解析与浏览逻辑部分移植自 **get-hanime**（Hanime 爬虫与 Kitty TUI 项目），原项目采用 MIT License，Copyright (c) 2026。
- 插件调度、界面桥接、站点验证窗口与原生下载复用 **link-downloader** 的插件宿主 API v1；宿主采用 GPL-3.0。
- 本插件包在 `vendor/` 中附带以下纯 Python 第三方库，均保留原始许可证（见 `vendor/LICENSES/`）：
  - **beautifulsoup4** 4.15.0（MIT License，见 `vendor/LICENSES/beautifulsoup4-LICENSE.txt`、`vendor/LICENSES/beautifulsoup4-AUTHORS.txt`）
  - **soupsieve** 4.1.5（MIT License，见 `vendor/LICENSES/soupsieve-LICENSE.md`）
  - **typing_extensions** 4.16.0（PSF-2.0 License，见 `vendor/LICENSES/typing_extensions-LICENSE.txt`）
