# Third-party notices

InquiryOS app 本身的许可是 AGPL-3.0-only，见 LICENSE 和 NOTICE。以下第三方组件随包附带，各自保留原许可。

| 组件 | 来源仓库 | 版本 / 提交 | 许可 | 包内文件 |
| --- | --- | --- | --- | --- |
| Tailwind CSS（Play CDN 浏览器构建） | https://github.com/tailwindlabs/tailwindcss | 3.4.17（发布提交 4f9f603e12b51cc53b8a09c7739b8f88c8eb87eb）；文件取自 https://cdn.tailwindcss.com，sha256 176e894661aa9cdc9a5cba6c720044cbbf7b8bd80d1c9a142a7c24b1b6c50d15 | MIT | app/static/vendor/tailwindcss-play-3.4.17.js，许可文本 third_party/licenses/tailwindcss-LICENSE.txt |
| htmx | https://github.com/bigskysoftware/htmx | 2.0.4（npm gitHead b82cf843e47e575dd8c2ad8fee547d8e2c3bb87f）；与 npm 包 htmx.org@2.0.4 的 dist/htmx.min.js 逐字节一致，sha256 e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447 | Zero-Clause BSD (0BSD) | app/static/vendor/htmx-2.0.4.min.js，许可文本 third_party/licenses/htmx-2.0.4-LICENSE.txt |
| Inter（字体） | https://github.com/rsms/inter | 4.1（官方发布包 Inter-4.1.zip 中的 web/Inter-Regular / Medium / SemiBold / Bold .woff2） | SIL Open Font License 1.1 | app/static/fonts/Inter-*.woff2，许可文本 third_party/licenses/Inter-4.1-OFL.txt |

这两个文件以前由页面从 cdn.tailwindcss.com 和 unpkg.com 加载，现在改为随包附带，安装后的页面不再从网络加载它们。Inter 字体也随包附带，页面不从 Google Fonts 加载字体；字体不可用时回退到系统字体。

Python 依赖（FastAPI、uvicorn、Pydantic、SQLAlchemy、Jinja2、python-multipart、httpx，以及用于本机加密保存连接凭据的 cryptography 51.0.1（Apache-2.0 OR BSD-3-Clause）及其依赖 cffi 2.1.1（MIT-0）、pycparser 3.12（BSD-3-Clause），用于读取附件的 pypdf 7.4.2（BSD-3-Clause，PDF 文字层）和 xlrd 2.0.2（BSD，旧版 .xls）等，版本见 requirements.lock.txt）在安装时由 pip 下载，不随包附带。

可选的 OCR 调用本机另外安装的程序，不随包附带，也不链接：Tesseract OCR（Apache-2.0）和 Poppler 的 pdftoppm（GPL-2.0 或 GPL-3.0，作为独立进程运行）。

没有引入 openbot 或其他非商业许可的代码。
