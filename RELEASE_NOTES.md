# Universal Video Downloader v1.4.0

新版默认打开下载中心。可按状态、文件名和来源筛选任务，选中后按入队顺序继续下载。临时网络错误会先重试当前文件。已保存视频缺少 HLS WebVTT 字幕时，可以单独补字幕，无需重新下载视频。

## 安装与校验

请从本页 Assets 下载所需文件和 `SHA256SUMS-v1.4.0.txt`。先核对与对应文件名同一行的 SHA-256，再安装。

| 系统 | 下载文件 | 安装方式 |
| --- | --- | --- |
| Windows 10 / 11 x64 | `UniversalVideoDownloader-v1.4.0-windows-x64-setup.exe` | 运行安装器，安装到当前用户。 |
| Windows 便携版 | `UniversalVideoDownloader-v1.4.0-windows-x64.zip` | 完整解压，运行 `UniversalVideoDownloader.exe`。 |
| Ubuntu 22.04+ / Debian 12+ amd64 桌面 | `UniversalVideoDownloader-v1.4.0-linux-amd64.deb` | 使用下方命令安装，从应用菜单启动。 |

Windows PowerShell：

```powershell
Get-FileHash .\UniversalVideoDownloader-v1.4.0-windows-x64-setup.exe -Algorithm SHA256
Get-Content .\SHA256SUMS-v1.4.0.txt
```

Linux：

```bash
sha256sum --check --ignore-missing SHA256SUMS-v1.4.0.txt
sudo apt install ./UniversalVideoDownloader-v1.4.0-linux-amd64.deb
```

## 升级与兼容性

- 升级前退出旧版。首次启动会从旧版 JSON 导入任务到本地 SQLite，保留原文件和备份。此后新旧版记录不再同步。不要用两个版本同时下载同一文件。
- Windows 文件未进行 Authenticode 签名，可能显示“未知发布者”。浏览器伴侣、百度网盘连接器和按分享加密记住提取码仅适用于 Windows。Linux 可手动输入 PikPak 提取码。
- 合并独立音视频或嵌入字幕需要将 FFmpeg 加入 PATH。本次不提供 macOS 安装包。

For non-commercial academic research, learning and authorized personal backup only. Respect copyright and access controls. No DRM circumvention.
