# Universal Video Downloader v1.4.1

新版默认打开下载中心，可筛选任务、按入队顺序续传，或单独补下载缺失的 HLS WebVTT 字幕。

## 本次更新

- 单击任务查看详情，双击已完成的视频打开本地文件。行尾按钮松手才执行，拖出即可取消。
- 右键任务可重试、暂停、补字幕或复制保存路径。右键媒体可编辑保存文件名、下载所选项。
- 可删除单条、多选或筛选范围内的任务记录，保留视频、字幕和续传缓存。记录变更或其他新版窗口正在下载时会阻止删除。
- 打包检查新增队列锁文件拦截。发布附件不包含本机下载记录、截图或用户配置。

## 安装与校验

请从本页 Assets 下载所需文件和 `SHA256SUMS-v1.4.1.txt`。先核对与对应文件名同一行的 SHA-256，再安装。

| 系统 | 下载文件 | 安装方式 |
| --- | --- | --- |
| Windows 10 / 11 x64 | `UniversalVideoDownloader-v1.4.1-windows-x64-setup.exe` | 运行安装器，安装到当前用户。 |
| Windows 便携版 | `UniversalVideoDownloader-v1.4.1-windows-x64.zip` | 完整解压，运行 `UniversalVideoDownloader.exe`。 |
| Ubuntu 22.04+ / Debian 12+ amd64 桌面 | `UniversalVideoDownloader-v1.4.1-linux-amd64.deb` | 使用下方命令安装，从应用菜单启动。 |

Windows PowerShell：

```powershell
Get-FileHash .\UniversalVideoDownloader-v1.4.1-windows-x64-setup.exe -Algorithm SHA256
Get-Content .\SHA256SUMS-v1.4.1.txt
```

Linux：

```bash
sha256sum --check --ignore-missing SHA256SUMS-v1.4.1.txt
sudo apt install ./UniversalVideoDownloader-v1.4.1-linux-amd64.deb
```

## 升级与兼容性

- 升级前退出旧版。首次启动会从旧版 JSON 导入任务到本地 SQLite，保留原文件和备份。此后新旧版记录不再同步。不要用两个版本同时下载同一文件。
- Windows 文件未进行 Authenticode 签名，可能显示“未知发布者”。浏览器伴侣、百度网盘连接器和按分享加密记住提取码仅适用于 Windows。Linux 可手动输入 PikPak 提取码。
- 合并独立音视频或嵌入字幕需要将 FFmpeg 加入 PATH。本次不提供 macOS 安装包。

For non-commercial academic research, learning and authorized personal backup only. Respect copyright and access controls. No DRM circumvention.
