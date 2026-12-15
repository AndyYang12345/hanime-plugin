# 第三方来源与署名

- 本插件的站点解析与浏览逻辑基于作者的 **hanime1.me Scraper** 项目（[hanime-cli](https://github.com/AndyYang12345/hanime-cli)，本地参考目录名 `get-hanime`），原项目采用 MIT License，Copyright (c) 2026；本插件在其基础上重写并接入 link-downloader 插件宿主。
- 插件调度、界面桥接、站点验证窗口与原生下载复用 **link-downloader** 的插件宿主 API v1；宿主采用 GPL-3.0。
- 本插件包在 `vendor/` 中附带以下纯 Python 第三方库，均保留原始许可证（见 `vendor/LICENSES/`）：
  - **beautifulsoup4** 4.15.0（MIT License，见 `vendor/LICENSES/beautifulsoup4-LICENSE.txt`、`vendor/LICENSES/beautifulsoup4-AUTHORS.txt`）
  - **soupsieve** 4.1.5（MIT License，见 `vendor/LICENSES/soupsieve-LICENSE.md`）
  - **typing_extensions** 4.16.0（PSF-2.0 License，见 `vendor/LICENSES/typing_extensions-LICENSE.txt`）
