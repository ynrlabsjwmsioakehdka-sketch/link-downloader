# 万象下载器

**2.12.2**　[下载后如何查看](docs/PRD.md) · [六平台实测](docs/解析复验.md) · [Windows 查看](docs/查看复验.md) · [Android 查看](docs/手机端复验.md) · [整体验收](docs/实测报告-2.12.2.md) · [发版说明](发布说明/2.12.2.md)

在「设置 → 常规」可以开启 Windows 登录后自动运行。新版修复素材库只有三四项时缩放窗口反复闪烁的问题。Android 的更新弹窗会提示是否需要授权安装。

粘贴一段分享文字，选择想保存的内容，直接进入下载队列。Windows 使用 PySide6，Android 使用 Compose。两端共享解析内核、素材适配器和多连接下载器。

[自有 Releases](https://github.com/ynrlabsjwmsioakehdka-sketch/link-downloader/releases) · [使用指南](docs/操作指南.md) · [2.12.1 验收](docs/实测报告-2.12.1.md) · [2.12 验收](docs/实测报告-2.12.md) · [2.11 实测报告](docs/实测报告-2.11.md) · [性能对比](docs/性能基准-2.11.md) · [问题反馈](https://github.com/ynrlabsjwmsioakehdka-sketch/link-downloader/issues)

![Windows 深色界面，使用离线样例展示不同类型的结果卡片](docs/screenshots/dark.png)

## 2.12.2 首次使用

[Windows 安装版](https://github.com/ynrlabsjwmsioakehdka-sketch/link-downloader/releases/download/v2.12.2/WanxiangDownloader-2.12.2-windows-setup.exe) · [Windows 便携版](https://github.com/ynrlabsjwmsioakehdka-sketch/link-downloader/releases/download/v2.12.2/WanxiangDownloader-2.12.2-windows.zip) · [Android 正式包](https://github.com/ynrlabsjwmsioakehdka-sketch/link-downloader/releases/download/v2.12.2/WanxiangDownloader-2.12.2-android.apk) · [浏览器扩展](https://github.com/ynrlabsjwmsioakehdka-sketch/link-downloader/releases/download/v2.12.2/WanxiangDownloader-2.12.2-extension.zip) · [校验文件](https://github.com/ynrlabsjwmsioakehdka-sketch/link-downloader/releases/download/v2.12.2/SHA256SUMS)

旧的 v2.8.0 安装包不会自动切到新更新源。请从本仓库的实际发布页选择同版本的万象下载器安装包，或从源码启动。下表中的文件名对应本版构建配置。

| 系统 | 安装方式 |
| --- | --- |
| Windows 10/11 x64 | 运行 `WanxiangDownloader-2.12.2-windows-setup.exe`。后续支持在应用内检查并安装升级。 |
| Windows 便携版 | 完整解压 `WanxiangDownloader-2.12.2-windows.zip` 后运行 `万象下载器\WanxiangDownloader.exe`。 |
| Android 10+ arm64 | 仅安装发布页提供的正式签名包 `WanxiangDownloader-2.12.2-android.apk`。如未提供，请保留原版。 |
| Chrome / Edge | 解压 `WanxiangDownloader-2.12.2-extension.zip`，按[扩展说明](extension/README.md)加载，在电脑端确认一次授权。 |

Windows 安装版和便携版均未使用 Authenticode 代码签名。首次下载请对照上方校验文件核验 SHA256。

Windows 版数据保存在 `%APPDATA%\WanxiangDownloader`。素材默认放在用户下载目录的 `WanxiangDownloader` 下，支持改目录及按平台、作者分层。Android 视频、归档包写入系统下载目录，图片和实况保存到相册。

## Windows 开机自启动

打开「设置 → 常规 → 开机自启动」。默认关闭，只影响当前用户。开启后登录 Windows 即在托盘运行，手动打开可唤醒主窗口。没有托盘时会显示主窗口。关闭开关后下次登录不再自动启动。

安装版与便携版共用一个启动项。移动便携版或改用另一份程序后，从新位置运行并开启开关。若已在 Windows 的「启动应用」中禁用，还需检查系统设置。

![常规设置中的开机自启动](docs/screenshots/update-2122/startup-on.png)

## 软件更新

从设置中检查新版本，或点击首页的新版本提示。查看更新说明后点「下载并安装」，下载时可取消。应用会核对 GitHub 正式附件的大小和 SHA-256。

- Windows 安装版先保存任务，再交给安装程序。便携版退出后替换程序文件，保留一份旧程序。两种方式更新成功后都会重新打开。
- Android 首次需要允许万象下载器安装应用。返回后自动复核 APK，最后由你在系统安装器确认更新。请先完成队列中的任务。
- 2.12.0 Android 和便携版仍沿用旧版入口，首次请从上方下载新版。旧品牌「链接解析下载器」的应用标识与新版不同，Android 需要单独安装，不能自动继承旧应用的私有数据。

## 从浏览器发送作品

打开「设置 → 浏览器扩展」或右击托盘图标选择「浏览器扩展」。点击「打开扩展文件夹」，按面板提示加载。使用旧扩展的用户需要先移除要求填写配对码的版本。在电脑端点一次「允许连接」，以后自动重连。可随时暂停接收或撤销单个浏览器的授权。

![浏览器连接管理](docs/screenshots/extension-connected.png)

## 下载后查看

- **刚完成**时点下载卡片。以后从左侧「素材库」按平台和类型筛选，或在历史中点有本地文件的记录。桌面还可以直接打开旧图集或文章目录。
- **看视频**时点画面切换播放和暂停，拖进度、改倍速或选择起止点。可以输出片段或单独提取音频。
- **看图文**时翻页放大。找到配套的实况视频或修复副本后才会出现相应按钮。详情提供复制文案、文件位置和再次导出。
- **读文章**时直接点正文里的媒体。Windows 可对旧版 HEVC 文件生成临时播放副本，Android 直接读取下载记录中的 ZIP。

## 使用

- Windows 右击托盘里的万象图标，选择「后台链接」开启预览或自动下载。默认只在前台提示。支持拖动素材库封面或查看器标题复制本地文件。切换版本前请从托盘退出旧版本。
- Android 在来源应用点「分享」选择万象下载器。使用前台剪贴板识别时，点提示后才提交链接。扩展和桌面快捷键仅适用于 Windows。

- 在输入框粘贴一个或多个分享链接。按 **Enter** 或 **Ctrl+Enter** 解析，**Shift+Enter** 换行。新复制的链接会在前台提示，确认后才请求网站。
- 抖音、B站、豆包、微信公众号、小红书、微信视频号共用一个入口。按内容提供清晰度、全部素材、图片或音频选项。原有网盘、磁力、Telegram、历史、评论、弹幕及剪辑入口保留。
- 公众号选择「离线图文包」。点已完成的记录离线阅读。需要在应用外使用时，保留完整目录或解压 ZIP 再打开 `index.html`。随包提供 Markdown 和 `manifest.json`。清单中 `complete` 为 false 时请查看 `missing`。迁移时保留整个目录。
- 平台可能要求验证或限制播放。桌面端可在公众号错误卡上选择「打开浏览器验证」。视频号仅返回封面时无法保存视频。详见[已测范围与限制](docs/实测报告-2.11.md)。
- 仅保存本人拥有或已获授权的内容。原图优先使用网站实际提供的文件。桌面版可在下载设置中关闭备用图修复。

## 从源码运行

Windows 下使用 Python 3.13。PowerShell 在工程根目录执行以下命令。网盘及 Telegram 引擎需要 Go，浏览器验证使用本机 Edge 或 Chrome。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-material.txt
.\.venv\Scripts\python.exe -m pip check
.\启动.bat
```

现有本机工程也可直接运行 `启动.bat`，脚本优先选用 `.venv`，其次为 `.venv-build`。双端构建、签名和安装包校验见[更新与发布](docs/更新与发布.md)。应用更新仅查询自有 Releases，解析内核独立校验、重启切换，支持恢复内置版本。

## 本版验证范围

桌面、Android 模拟器与线上升级的实测范围见[升级验收](docs/实测报告-2.12.2.md)。不同手机的权限页、解码器和后台策略仍需实机验证。视频号公开样本未返回可下载流。详见下方的分项记录。

## 工程资料

[本轮验收](docs/实测报告-2.12.2.md) · [性能对比](docs/性能基准-2.11.md) · [PRD](docs/PRD.md) · [架构与迁移](docs/架构.md) · [更新与发布](docs/更新与发布.md) · [六平台历史实测](docs/实测报告.md) · [公众号专项](docs/公众号验收.md) · [受限样本](docs/平台-2.11.md) · [迭代记录](docs/迭代记录.md) · [Release 说明](发布说明/2.12.2.md)

本工程在 link-downloader 和万象素材台的基础上演进，沿用 [GPL-3.0](LICENSE)。保留原作者 Copyright (C) 2026 MoyerZhang-Claude 及[第三方声明](THIRD_PARTY_NOTICES.md)。各平台商标仅用于识别对应的服务。使用本软件不产生第三方内容授权。反馈问题时请勿提交个人登录信息、临时下载地址或私密内容。
