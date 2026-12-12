# Android 2.10.0 验收记录

> 这份报告保留 2.10.0 历史结果。当前版本见 [2.11.0 双端实测报告](实测报告-2.11.md)。

2026 年 12 月 12 日，Windows 主机，Android SDK 37，Build Tools 36.0.0，Gradle 9.8.2，CPython 3.13.2。

## 已交付的测试包

| 项目 | 结果 |
| --- | --- |
| 产物 | `dist/installer/WanxiangDownloader-2.10.0-android-debug.apk`，74,016,798 字节 |
| SHA-256 | `9ec413e86ff5d728bd948ad33316d3305744f2eccb84be76d67ef89b66f678ca` |
| 安装身份 | 万象下载器 · 测试，`io.github.ynrlabsjwmsioakehdka.wanxiang.debug`，versionCode 22，arm64-v8a，Android 10 起，目标 API 36 |
| 编译及核对 | `:app:assembleDebug` 末轮增量构建用时 34 秒，执行 9 项，42 项已是最新。aapt 核对包名和架构，apksigner 的 v2 校验通过。复制后再次核对散列一致 |

此包与正式版的应用 ID、数据目录和历史记录相互独立。它仅供验证，不能提交为正式更新附件。本次没有用正式密钥签名或进行覆盖升级。发行时应由维护者运行 `:app:exportReleaseApk`，再执行 [发布校验](../tools/check_release.py) 并比对历史签名。

## 实际运行结果

### APK 内的解析器

[验包工具](../android/verify_debug.py) 解出当前 APK 中的 `app.imy` 和 `requirements-common.imy`。在全新的临时用户目录里，宿主 CPython 以 `-I -S` 启动，仅将这两个归档加到标准库路径前，检查桥和核心的模块来源，复用[双轨解码测试](../tools/verify_phone_streams.py)。不导入本机账户、站点登录信息和系统安装的第三方 Python 包。文件在测试结束后删除。

- 逐一编译工作树里的 Python 模块，和 APK 内反序列化后的 51 个代码对象比对一致，含本轮更新的 HTTP 错误处理、内核切换、公众号归档和库查询。另校验生成的版本锁，运行时内核为 `2026.12.06`，EJS 为 `0.9.0`。检查到清单、DEX、字体、Python 动态库和 arm64 网盘引擎。
- 抖音、B站、小红书、豆包、微信公众号、视频号六个适配器在隔离进程中完成实例化。通过该 APK 的桥执行了 SQLite 搜索和单项文案回读，以及归档视频区间读取。完整平台网络覆盖另见[六平台实测](实测报告.md)。
- 在同一隔离环境中，包内 `ydl_opener` 通过 yt-dlp 向回环地址上的本地 HTTP 服务连续发出 12 个 GET 请求。服务每次返回带正文的 HTTP 503。12 次均确认异常响应已关闭，`_http_code` 仍能读出 503，供后续重试判断。
- 以下联网测试调用包内的 URL 提取、解析和首选格式下载。分轨时由主机 FFmpeg 无损合并，随后使用 `-xerror -map 0:v:0 -map 0:a:0 -f null -` 解码整段。记录未包含用户原始短链和动态资源 URL。

| 样本 | 包内解析和下载 | FFmpeg 双轨解码 |
| --- | --- | --- |
| 用户截图小红书短链 | 小红书适配器解析 2.03 秒，下载 3.95 秒，7 次进度回调，10,769,965 字节，SHA-256 前缀 `59cef785f6327890` | 返回 0。1080×520，H.264 High，60 fps，HE-AAC 44.1 kHz 立体声。界面的 520p60 指帧高 |
| 小红书另一条公开 .cn 短链 | 解析 1.70 秒，下载 2.31 秒，3,714,878 字节，SHA-256 前缀 `56fb6e3edfa8904e` | 返回 0。1280×720，H.264，30 fps，HE-AAC 44.1 kHz 立体声 |
| [B站 BV1GJ411x7h7](https://www.bilibili.com/video/BV1GJ411x7h7) | 12.6 原生解析 1.92 秒，返回 1080P、720P、480P、360P，选择 1080P。下载 19.44 秒，30 次进度回调，视频 69,759,161 字节、音频 5,408,198 字节 | 返回 0。合并 75,234,063 字节，1920×1080，H.264 High，25 fps，AAC 48 kHz 立体声 |

在已配置构建依赖的工程根目录使用以下命令复查。省略 `--video-url` 时只检查本地 APK。联网样例可随站点的网络、地区、权限和可用画质变化。

```powershell
android\gradlew.bat -p android :app:assembleDebug --offline --no-daemon --max-workers=1 "-Dorg.gradle.jvmargs=-Xmx1280m -XX:MaxMetaspaceSize=512m -Dfile.encoding=UTF-8" "-Pkotlin.compiler.execution.strategy=in-process"
python android/verify_debug.py --video-url 'https://www.bilibili.com/video/BV1GJ411x7h7'
```

### 自动化回归

运行 `python -m pytest -q android/test_library.py android/test_local_reader.py tests/test_platform_recovery.py --disable-warnings`，31 项通过。测试环境中的 requests 对其依赖版本给出警告，APK 隔离测试使用 APK 内自带依赖。

| 范围 | 具体证据 |
| --- | --- |
| [历史与内存控制](../android/test_library.py) | 603 条同时间戳记录，每条长文案超过或等于 4096 字符。每页 48 条，全部翻页顺序稳定且无重复或遗漏，在第 500 条以外命中真实字符 `_` 和 `%`。首屏 JSON 小于 32 KiB，详情按 URI 获取文案。模拟两张各 500 项的解析缓存，保留指定 3 项和最近 30 项 |
| [归档阅读](../android/test_local_reader.py) | 中文及转义文件名、嵌套 source、ZIP64、封面、错标音轨、附录、超限索引、取消解压。用 FFmpeg 构造 2 秒 320×180 H.264/AAC 素材，比较归档字节区间、按需释放出的文件与原文件完全相同，双轨完整解码通过 |
| [解析回退](../tests/test_platform_recovery.py) | 小红书与 B站解析的选流、失败与回退等可重复测试。联网结果以本页表格为准 |

## 实现复查与设备边界

1. 列表查询、MediaStore 打开、封面和 ZIP 读取放在 IO 协程里，切换筛选时取消过期请求。缩略图用 8 MiB LRU，最多并行读取两项。图册顺序与逻辑文件名单独保存，可兼容旧 URI 列表及同名素材被系统重命名的情况。大图请求尺寸为 2304×2304，支持双击和双指缩放至 6 倍，原文件导出保留原字节。仅当找到真实原图与 `_clean` 文件对时出现对比操作。手机端不运行桌面的 OpenCV 修复器。
2. 归档目录最多 4096 项，正文入口最多 3 MiB。未压缩音视频通过内部只读 ArchiveProvider 提供带偏移和长度的文件描述符，避免先把整条视频复制到缓存。压缩成员按需分块读取，可取消，离开时清理临时文件。设计依据为 Android 的 [AssetFileDescriptor](https://developer.android.com/reference/android/content/res/AssetFileDescriptor) 及 Media3 的 [ContentDataSource](https://raw.githubusercontent.com/androidx/media/release/libraries/datasource/src/main/java/androidx/media3/datasource/ContentDataSource.java)。纯文本预览限前 256 Ki 字符，未知格式保留另存及分享入口。
3. 公众号视频落盘前用 MediaExtractor 检查视频轨、有效宽高和同步样本，并由 MediaCodecList 核对解码器，失败交给备用源。Media3 播放时发现未选中视频轨会暂停并报错。页面仅创建当前播放项，后台暂停，退出释放，离开再返回同一详情中的媒体时保留进度和倍速。缓冲设置为 1.5 至 12 秒、目标 24 MiB。上述数字是配置值，实测设备内存还应计入图像缓存和系统解码器。
4. 本机没有可用 Android 模拟器或系统镜像，未操作用户手机。以上结果未覆盖 ART / Chaquopy 真机加载、MediaCodec 硬件首帧、原生 MediaMuxer、Media3 Transformer、授权弹窗、触控流畅度和实际内存峰值。没有 Android 界面截图。

## 真机回归清单

| 操作 | 通过条件 |
| --- | --- |
| 在 arm64 手机分享小红书短链和 B站视频，排队后快速取消再重试，完成后点卡片、通知、历史、素材库 | 显示实际保存的质量，四个入口回到同一个项目，相近标题不串项；重新启动后可离线打开 |
| 进入含视频、音频、图文和附录的公众号，断网后播放并前后拖动，切换媒体，退后台再回来 | 音视频同时正常，只有一个音源；后台停止，重返页面不会突然出声。缺失视频源或不支持的编码能得到提示 |
| 切换 0.5×、1.5×、2×，分别截取非开头片段与提取音频，导出过程中取消一次 | 输出 MP4、M4A 可重新读取，原件不变，取消无半成品，且能从归档内视频直接导出 |
| 多次下载同一组实况图，滑动、双击放大、切换实况和真实修复副本，删除首图再进入 | 图册顺序和配对正常，仍能查看剩余成员；复制文案、分享、单项导出和所在目录可用 |
| 在历史库连续切换平台与类型、检索文案、连续进入退出详情，观察系统内存与掉帧 | 最新筛选结果稳定，离开后无残留播放和持续增长的播放器、描述符、缓存文件；用设备性能工具留存内存、首帧和卡顿数据 |
