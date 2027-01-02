# Universal Video Downloader v3.0.0

本地预览版，未公开发布。新增多链接导入、独立重试、计划核对和批次库。批次可追加至当前下载队列。导入页只处理公开链接，网盘分享与自定义访问设置继续使用单条入口。

升级无需迁移。请等现有下载结束，退出旧版后再使用新版。恢复需要手动触发；旧版重新保存任务时可能丢失批次名称。以下公开安装包与校验值仍适用于对应的旧版本。

## v2.5.0

本地预览版，未公开发布。新增按来源控制并发、异常分类、手动暂停与队列顺序恢复、筛选与归档预览、短时撤销删除和 Windows 系统托盘。手动启动恢复，不会自动访问旧来源。原有记录无需迁移；旧客户端重新保存记录时可能丢失新增的暂停与排序信息。请勿让多个版本同时写入同一任务目录。

## v2.1.0 开发基线

开发中，尚未发布安装包。任务中心默认同时下载 3 个文件，可调为 1 至 6 个，支持追加、调整等待顺序、单项控制和全局暂停。默认不自动启动上次未完成的任务。

直链、HLS 和字幕下载共享带宽预算。yt-dlp 按文件限速，外部连接器使用自身设置。升级无需迁移历史记录。以下安装包及摘要仅适用于已发布的旧版。

# Universal Video Downloader v2.0.0

本版提供 Windows x64 安装器、便携 ZIP 和 Linux amd64 DEB，不提供 macOS 安装包。升级前请退出旧客户端并备份本地任务记录。

## 从 v1.4.2 升级的变化

- 任务详情：选中一项并打开“详情”，查看进度、已保存字节和失败处理建议。支持已完成文件的手动检查与预览。
- 恢复与校验：可识别的临时媒体链接过期时，在重试预算内重新解析原页面。只有唯一匹配原媒体时才更换地址；身份不明、需登录或访问受限时停止自动恢复。常规单文件任务完成前检查文件是否可读、非空及是否明显为错误页。
- 检索与预览：按画质、格式、来源、字幕筛选，预览元数据。可主动提取支持的本地文件或公开直链的静帧，不自动播放。
- 队列：支持延时开始、立即开始、取消定时、标题或时长排序、按来源或日期归档、传输限速。排队时不覆盖已有同名文件，历史续传不改保存位置。
- 偏好：增加深色外观、减少动效、完成提示音和手动更新检查。仅提供官方发布页入口，不自动下载或执行安装器。

## 安装与校验

请从本页 Assets 下载所需文件和 `SHA256SUMS-v2.0.0.txt`。先核对与对应文件名同一行的 SHA-256，再安装。

| 系统 | 下载文件 | 安装方式 |
| --- | --- | --- |
| Windows 10 / 11 x64 | `UniversalVideoDownloader-v2.0.0-windows-x64-setup.exe` | 运行安装器，安装到当前用户。 |
| Windows 便携版 | `UniversalVideoDownloader-v2.0.0-windows-x64.zip` | 完整解压，运行 `UniversalVideoDownloader.exe`。 |
| Ubuntu 22.04+ / Debian 12+ amd64 桌面 | `UniversalVideoDownloader-v2.0.0-linux-amd64.deb` | 使用下方命令安装，从应用菜单启动。 |

Windows PowerShell：

```powershell
Get-FileHash .\UniversalVideoDownloader-v2.0.0-windows-x64-setup.exe -Algorithm SHA256
Get-Content .\SHA256SUMS-v2.0.0.txt
```

Linux：

```bash
sha256sum --check --ignore-missing SHA256SUMS-v2.0.0.txt
sudo apt install ./UniversalVideoDownloader-v2.0.0-linux-amd64.deb
```

Windows 文件未进行 Authenticode 签名，可能显示“未知发布者”。请核对官方下载来源和 SHA-256。浏览器伴侣、百度网盘连接器和加密记忆提取码仅适用于 Windows；Linux 可手动输入 PikPak 提取码。

## 兼容与限制

通用 HLS 和 HTTP 直链已更新资源标识。旧版通用记录无法证明版本一致时不会自动继续，即使当前链接没有查询参数；请重新解析、核对来源后另存下载。原记录、缓存和成品保留，有独立站点标识的恢复路径仍会核验后复用。

沿用原任务数据库、分享码存储和缓存。关闭软件会取消定时，未完成项可手动继续。提取静帧需要 FFmpeg，检查媒体轨道需要 ffprobe。基础检查不能证明视频完整可播，也不替代全片解码或来源提供的校验和。百度网盘等外部工具自管目录与传输。

请仅用于获准保存的内容和非商业研究。遵守当地法律、版权和平台条款，不支持绕过 DRM 或访问控制。详见 [README](https://github.com/vemodalen-x/universal-video-downloader/blob/v2.0.0/README.md) 和 [许可协议](https://github.com/vemodalen-x/universal-video-downloader/blob/v2.0.0/LICENSE)。
