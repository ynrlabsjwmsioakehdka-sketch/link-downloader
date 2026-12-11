# v2.8.0 — 万象素材台能力接入版

这一版在上游 `MoyerZhang-Claude/link-downloader` v2.7.0 的界面与框架上，把「万象素材台」已经跑通的六大平台采集能力接进来：**界面几乎没动**，动的是解析与下载内核。

## 新增

- **豆包**（AI 生成图/视频/分享页）：走自研适配器 `app/material_studio/adapters/doubao.py`，免登录取无水印原图原视频。
- **微信公众号文章**：正文图（`wx_fmt` 原图替换）、音频、内嵌视频、封面一次归档，可导出 Markdown / HTML 离线包。
- **微信视频号**：走视频号解析适配器，支持分享口令与 `channels.weixin.qq.com` 链接。
- **本地去水印兜底**：抖音原图不可用时可选本地修复（OpenCV + numpy，桌面端），状态在卡片上标「已去水印 / 沿用原图」。
- **统一素材目录与命名**：按平台/作品归档，目录可写校验，一键打开结果目录。
- **采集助手**：抖音主页/批量链接转卡片队列，带限流与风控间隔。

## 没有变的

- 首页仍然是「居中大输入框 + 剪贴板提示 + 选项胶囊 + 流式卡片」，六大平台靠自动识别，不新增平台 Tab。
- 抖音 / B站 / 小红书 / 快手 / YouTube / X / Instagram / TikTok / 网盘 / BT 的原有路径全部保留；新适配器只在豆包、公众号、视频号上强制接管，其余平台**优先走自研，失败自动回退原版解析**。

## 安装

- Windows：`LinkDownloader-2.8.0-windows-setup.exe`（Inno Setup，含 ffmpeg 与网盘引擎）。
- Android：`LinkDownloader-2.8.0-android.apk`（arm64，Android 10+）。

## 校验

```
SHA256(LinkDownloader-2.8.0-windows-setup.exe) = E604E94CCB5EEB81C39B5B1BC7337AAD6BA230BC72F35BA118646B7370EDCB99
```

## 许可

上游为 GPL-3.0，本项目沿用同一许可；自研部分见 `LICENSE` 与 `docs/万象素材台能力接入说明.md`。
