# Universal Video Downloader v1.4.2

批量下载时，遇到暂时无法完成的文件，可以先下载下一项，稍后再继续。

## 本次更新

- 点底栏“停止…”或右键当前任务，选择“暂缓当前项，继续下一项”。稍后可筛选“已暂缓”并继续下载。能否从原进度续传取决于来源和可用缓存。
- 通过“本次队列”或“最近一批”查看排队任务。重启后，右键有同批记录的任务，选择“查看同批任务”可按原入队顺序查看。
- 在批次内搜索、重试和清理记录只作用于可见结果。删除记录会保留视频、字幕和续传缓存。
- 停止整批前需要确认。任务切换后，旧菜单和延迟到达的操作通知不会误停下一项或覆盖其状态。

## 安装与校验

请从本页 Assets 下载所需文件和 `SHA256SUMS-v1.4.2.txt`。先核对与对应文件名同一行的 SHA-256，再安装。

| 系统 | 下载文件 | 安装方式 |
| --- | --- | --- |
| Windows 10 / 11 x64 | `UniversalVideoDownloader-v1.4.2-windows-x64-setup.exe` | 运行安装器，安装到当前用户。 |
| Windows 便携版 | `UniversalVideoDownloader-v1.4.2-windows-x64.zip` | 完整解压，运行 `UniversalVideoDownloader.exe`。 |
| Ubuntu 22.04+ / Debian 12+ amd64 桌面 | `UniversalVideoDownloader-v1.4.2-linux-amd64.deb` | 使用下方命令安装，从应用菜单启动。 |

Windows PowerShell：

```powershell
Get-FileHash .\UniversalVideoDownloader-v1.4.2-windows-x64-setup.exe -Algorithm SHA256
Get-Content .\SHA256SUMS-v1.4.2.txt
```

Linux：

```bash
sha256sum --check --ignore-missing SHA256SUMS-v1.4.2.txt
sudo apt install ./UniversalVideoDownloader-v1.4.2-linux-amd64.deb
```

## 升级与兼容性

- 升级前退出旧版。首次启动会从旧版 JSON 导入任务到本地 SQLite，保留原文件和备份。此后新旧版记录不再同步。不要用两个版本同时下载同一文件。
- Windows 文件未进行 Authenticode 签名，可能显示“未知发布者”。浏览器伴侣、百度网盘连接器和按分享加密记住提取码仅适用于 Windows。Linux 可手动输入 PikPak 提取码。
- 合并独立音视频或嵌入字幕需要将 FFmpeg 加入 PATH。本次不提供 macOS 安装包。

For non-commercial academic research, learning and authorized personal backup only. Respect copyright and access controls. No DRM circumvention.
