# Universal Video Downloader

把获准保存的课程或研究视频链接粘贴到桌面端，选择播放列表里的几节课、画质和可用字幕，即可按顺序下载。支持 HLS（m3u8）、视频直链和 yt-dlp 可解析的网页。

**[Windows x64 安装包][setup]** · **[Linux amd64 DEB][deb]** · [Windows 便携 ZIP][zip] · [SHA-256][checksum] · [v1.4.0 说明][release]

升级前请关闭旧版。首次启动会将原任务记录导入本地 SQLite，保留原 JSON 和备份。新旧版本不再同步任务记录，请勿同时下载同一文件。

**首次使用**

1. 下载所需的安装包，按[安装说明](RELEASE_NOTES.md)核对 SHA-256。Windows 10/11 x64 可运行安装器或解压便携 ZIP；Ubuntu 22.04+ / Debian 12+ amd64 桌面环境用 `sudo apt install ./UniversalVideoDownloader-v1.4.0-linux-amd64.deb` 安装。
2. 先点击“新建下载”。粘贴链接并点击“解析媒体”，选中需要的视频，确认保存目录、画质和字幕。
3. 点击“开始下载”或“下载选中项”。需要合并独立的音视频流或嵌入字幕时，请先安装 FFmpeg 并将其加入 `PATH`。

**English quick start.** Download and verify the Windows x64 ZIP, extract the entire folder, and run `UniversalVideoDownloader.exe`. Paste an authorized video or playlist URL, choose **解析媒体** (Analyze), select the items you need, then choose **下载选中项** (Download selected). The optional Chrome/Edge companion can send media from the current tab after you click its detection button.

v1.4.0 支持 Windows 和 Linux 安装包，未发布 macOS 安装包。使用范围见[非商业许可证](LICENSE)，版本差异见[更新记录](CHANGELOG.md)。

[setup]: https://github.com/vemodalen-x/universal-video-downloader/releases/download/v1.4.0/UniversalVideoDownloader-v1.4.0-windows-x64-setup.exe
[deb]: https://github.com/vemodalen-x/universal-video-downloader/releases/download/v1.4.0/UniversalVideoDownloader-v1.4.0-linux-amd64.deb
[zip]: https://github.com/vemodalen-x/universal-video-downloader/releases/download/v1.4.0/UniversalVideoDownloader-v1.4.0-windows-x64.zip
[checksum]: https://github.com/vemodalen-x/universal-video-downloader/releases/download/v1.4.0/SHA256SUMS-v1.4.0.txt
[release]: https://github.com/vemodalen-x/universal-video-downloader/releases/tag/v1.4.0
[latest]: https://github.com/vemodalen-x/universal-video-downloader/releases/latest

浏览器伴侣、随安装包提供的百度网盘连接器和加密提取码记忆目前仅支持 Windows。Linux 和 macOS 的 PikPak 分享可手动输入提取码。核心功能为媒体解析、下载、断点续传和本地历史任务恢复。

## 源码功能

- 输入网页 URL、百度网盘分享、PikPak 公开分享、`.m3u8` URL、普通视频直链或 YouTube 视频 URL。
- 识别带四位提取码的百度网盘分享，通过用户已授权的本地连接器转存并下载完整分享目录；下载结果未确认完整时不会标记成功。
- 解析 PikPak 公开分享中的视频和嵌套文件夹；受保护的分享可在高级选项中输入提取码。
- 自动扫描网页源码和外链脚本中的 HLS/m3u8 地址。
- 静态扫描没有结果时，自动切换到 `yt-dlp` 通用网页解析器。
- Windows 包提供可选的 `curl_cffi` HTTP 兼容传输。Linux 包使用常规 HTTP 传输。
- 自动识别普通视频直链，例如 `.mp4`、`.webm`、`.mov`、`.mkv`、`.m4v`。
- 使用 `yt-dlp` 支持 YouTube 视频解析、下载和音视频合并。
- 提供 Chrome/Edge 浏览器伴侣：用户主动点击后检测当前标签页已经加载的公开 HLS、DASH 和视频直链，并发送到桌面端解析。
- 支持 yt-dlp 播放列表展开、多选和顺序批量下载，单个失败不会中断剩余队列。
- 媒体列表支持标题/来源关键词搜索和标题自然排序（第 2 项排在第 10 项之前）；只下载当前可见的选中项，执行顺序与列表一致。
- 队列启动前原子保存全部待下载条目；停止或退出后，尚未轮到的项目也能在任务记录中找到。当前会话可一键重试未完成项，保留原路径和记录标识。还支持重启后跨来源批量继续。
- 提供最佳质量、最高 1080p、最高 720p 和较小文件四种下载策略。
- 解析并展示可用格式的分辨率、帧率、HDR、音视频编码、码率、大小和协议。
- 可选择人工字幕或自动字幕，输出 SRT、VTT、ASS，并在 FFmpeg 可用时嵌入视频。
- 自动解析 HLS master playlist，并默认选择分辨率/码率较高的清晰度，支持 `EXT-X-BYTERANGE` 复用资源分片和初始化段。
- HLS 分片并发下载，支持暂停、继续、停止和失败后续传；临时签名变化后仍按稳定媒体标识复用原分片缓存。
- 普通 HTTP 视频使用内部恢复缓存和固定大小的显式 Range 请求实现断点续传；连接中断后会在有限次数内从最新字节位置自动重试，并兼容拒绝开放字节范围的媒体服务器。
- 续传时校验服务器 `Content-Range` 起止位置并使用未压缩字节流；响应不匹配时保留内部缓存，目标目录只生成校验完成的正式视频。
- 拒绝把空响应、错误网页或播放列表文本保存成视频；服务器提供强 ETag 时，续传会校验文件版本，并在重启后继续使用哈希校验信息。
- PikPak 临时媒体地址失效时，会按稳定文件标识刷新地址并继续已有断点。提取码不写入日志；Windows 支持在独立加密存储中记住。
- 多文件队列严格串行；可恢复错误会在当前文件上进行最多 3 次队列级尝试，连续失败后保留内部续传缓存并继续处理下一项。
- 下载前自动识别重复选择、保存文件夹中已存在的同名文件和仍可访问的已完成记录；命中后直接跳过，不覆盖、不改名，也不重复下载。
- 支持常见 HLS AES-128 加密分片。
- 自动重试临时网络错误，并尊重服务器的 `Retry-After` 限流指示。
- 按访问拒绝、链接失效、限流、服务器异常、磁盘权限等类别提供恢复建议。
- 本地任务记录支持完成、失败、停止和异常退出后的状态恢复；选择失败、停止或中断记录后可直接点击“继续下载”。
- 下载进度采用限频刷新、平滑速度和 ETA，长播放列表使用聚合状态块避免界面卡顿。
- 准备、未知大小和封装阶段使用忙碌进度；已知进度平滑过渡，不超过实际报告值。暂停、停止和完成会停止动效，高级选项提供本次会话的“减少动效”开关。
- 任务历史按行增量刷新，保留选中项和滚动位置；任务完成后记录实际输出格式、文件路径和大小。使用 SQLite 事务写入本地历史。
- 日志和历史记录会移除 URL 用户信息、查询参数、临时签名及常见 Token 字段。
- 使用适配 Windows 16/32/64/256px 的专业品牌图标，窗口、EXE 与桌面快捷方式保持一致。
- 可保留本地缓存，便于下载中断后继续。

## 支持的视频类型

| 类型 | 支持情况 | 说明 |
| --- | --- | --- |
| HLS / m3u8 | 支持 | 支持 master playlist、多清晰度、普通/字节范围分片、初始化段、续传和 AES-128 |
| 普通视频直链 | 支持 | 支持 mp4、webm、mov、mkv、m4v 等常见扩展 |
| 百度网盘分享 | 支持 | 通过随 Windows 便携包提供的 BaiduPCS-Go 连接器处理；需要用户自己的百度账号授权、可用网盘空间和正确提取码 |
| PikPak 公开分享 | 支持 | 支持可匿名访问的分享、提取码、完整嵌套文件夹遍历和不限数量的视频候选；直链支持断点续传和过期地址刷新 |
| YouTube | 支持 | 通过 yt-dlp 解析，通常需要 ffmpeg 合并音视频 |
| 通用网页媒体 | 支持 | 静态扫描失败后通过 yt-dlp 的站点提取器尝试解析 |
| 浏览器当前页检测 | 实验性支持 | Chrome/Edge 主动检测，不读取 Cookie，不常驻监听浏览历史 |
| DASH / MPD | 部分支持 | yt-dlp 能识别的公开资源可下载，尚无原生 MPD 解析器 |
| DRM 内容 | 不支持 | 不绕过 Widevine、FairPlay、PlayReady 等 DRM |

## 从源码运行

建议使用 Python 3.11 或更高版本。当前代码也可在 Python 3.10 下运行，但 `yt-dlp` 已提示未来会逐步弃用 Python 3.10。

```powershell
python -m pip install -r requirements.txt
python m3u8_desktop_app.py
```

默认保存目录：

```text
%USERPROFILE%\Downloads\Video Downloader
```

## 使用流程

默认打开下载中心，左侧显示不同状态的任务数量。右侧可按文件名、来源或保存位置搜索，筛选按钮提供更细的状态分类。单击任务查看保存路径和失败原因，双击任务正文可打开所在文件夹。按 `Ctrl+N` 新建，`Ctrl+F` 搜索（macOS 使用 `Command`）。下载期间可以切换页面，底栏保留当前文件、进度及可用控制，点击定位图标返回当前任务。开启“下载设置 → 减少动效”可关闭页面过渡与进度插值。

1. 点击“新建下载”，在“媒体链接”中粘贴视频页面 URL、百度网盘分享、PikPak 分享、`.m3u8`、普通视频直链或 YouTube 链接。
2. 点击“解析媒体”，客户端会按专用 yt-dlp 提取器、静态扫描、HLS 解析和通用提取器查找媒体。
3. 播放列表默认选择第一项，可按住 `Ctrl` 或 `Shift` 多选，也可点击“全选”或“取消选择”；媒体列表内支持 `Ctrl+A` 全选和 `Esc` 取消选择。普通链接会选择推荐项。
4. 在右侧确认保存位置、质量策略和字幕选项；单项可编辑文件名，多项按各自标题命名。不适用于当前媒体的质量和字幕设置会禁用。“格式详情”可查看当前条目的技术参数。
5. 点击“开始下载”或“下载选中项”；保存文件夹中已有同名文件或存在可用的已完成记录时，客户端会自动跳过并显示数量，只下载缺少的项目。
6. 百度网盘首次使用时，打开“高级选项”设置窗口并点击“连接百度网盘”，在独立连接器终端完成自己的账号登录；客户端不会读取终端输入。
7. 分享要求提取码或提取码错误时，会自动打开高级设置并聚焦提取码输入框；输入后按回车重新解析。百度网盘为四位，PikPak 按分享者提供的完整内容输入；也支持链接中的 `pwd` 或 `s_code` 查询参数。
8. 需要手动设置 `Referer`、并发数或缓存策略时，也可使用“高级选项”。并发数必须是 1 到 32 的整数，输入错误会保留当前媒体并提示修正。
9. 下载失败、停止或异常中断后，在“未完成”选择对应项目并点击“继续下载”；客户端会重新确认媒体、恢复原文件名，并复用内部恢复缓存、HLS 分片、连接器断点或 yt-dlp 临时文件。

更换链接后旧媒体、旧进度及该来源的提取码和 Referer 会清空，需要重新解析。解析或下载期间，来源与保存设置暂时锁定，避免重复启动或中途改动不生效；下载结束后恢复编辑。取消全部选择会同步禁用下载按钮。

搜索支持多个关键词，不区分大小写；筛选隐藏的项目会取消选中，清空搜索不会偷偷恢复它们。“全选”只选择筛选结果。选择“标题升序/降序”后，批量下载按屏幕上的顺序执行。

停止或部分失败后，可在“活动日志”页点击“重试未完成”，继续本次队列中失败或尚未开始的文件。更换来源后该快捷队列会清空，任务记录仍保留。

### 重启后继续下载

1. 在侧栏选择“未完成”。用 `Ctrl` 或 `Shift` 多选后点击“继续所选”，或搜索、按状态筛选后点击“继续筛选结果”。在“全部任务”中清空搜索后，“继续全部未完成”会处理所有可重试记录。打开应用不会自动联网恢复任务。
2. 新任务按原入队顺序逐项恢复，沿用原保存位置、画质、字幕偏好、并发数和缓存选项。旧版记录没有完整的队列顺序和偏好，批量恢复时按旧记录的更新时间排序，使用默认设置。
3. 连续的同一来源只解析一次。单个文件遇到可重试错误时，队列最多尝试 3 次，再继续下一项。找不到原媒体、链接失效或缺少提取码时，查看该行的原因，单独点击“继续下载”重新确认。Windows 上已记住的提取码只用于对应分享。
4. 已完成的媒体和已有同名文件不会被批量覆盖。发现空文件或文件比记录的已下载量小时会要求核对。存在同名文件不代表内容已经过完整性验证。百度网盘目录由连接器管理。
5. 已生成视频但原生 HLS 的外置 WebVTT 字幕未完成时，筛选“待补字幕”，选择任务并点击“补下载字幕”。客户端只补缺失的语言，不重新下载视频，也不覆盖已有字幕。需保留原视频并能重新解析出字幕轨道；不适用于 yt-dlp 字幕或源站未提供的字幕。

HLS 下载期间可用“合并部分”导出已完整下载的分片，生成带 `.partial` 标记的预览文件；它不代表整个视频已下载完成。没有可用分片时不会生成空文件，重复点击不会并发导出，导出失败不影响原下载队列。完整合并和缓存清理会等待当前导出结束。

列表底部显示所选任务的状态或失败原因。“打开文件夹”按媒体类型定位保存目录；原目录已移除时打开最近仍存在的上级目录，不会创建空目录，磁盘未连接时在当前页提示。

活动日志只读，最多保留最近 2000 行，单条内容经脱敏后限制为 1000 字符；Authorization、Cookie、查询签名及提取码不会原样显示。查看较早日志时，新日志不会强制跳到底部，滚回底部后恢复跟随。

## 浏览器伴侣

浏览器伴侣用于补充动态页面发现能力。扩展只有 `activeTab`、`scripting` 和 `nativeMessaging` 权限；只有用户点击“检测当前页面”时，才会读取当前标签页 DOM 与 Resource Timing 中已经加载的公开媒体地址。

正式便携包中的安装步骤：

1. 在桌面端点击“连接浏览器”并确认；也可手动运行 `install_browser_companion.ps1`。
2. 打开 `chrome://extensions` 或 `edge://extensions`，开启“开发者模式”。
3. 点击“加载已解压的扩展程序”，选择安装脚本输出的扩展目录。
4. 在视频页面先播放几秒，点击扩展图标和“检测当前页面”，再把候选发送到桌面端。

浏览器发送的媒体地址会进入最多 20 条、15 分钟过期的本地收件箱。收件箱使用 AES-GCM 加密；Windows 上密钥由当前用户 DPAPI 保护。扩展不会接收或发送 Cookie、Authorization、账号密码和浏览器历史。

## 本地数据与隐私

任务记录保存在本机的 `history.sqlite3`，默认位置：

- Windows：`%LOCALAPPDATA%\UniversalVideoDownloader\history.sqlite3`
- Linux：`$XDG_STATE_HOME/UniversalVideoDownloader/history.sqlite3`，未设置时使用 `~/.local/state/UniversalVideoDownloader/`。
- macOS：`~/Library/Application Support/UniversalVideoDownloader/history.sqlite3`

首次启动时，自动导入同目录的旧版 `history.json`（损坏时尝试 `history.json.bak`），不改写原文件。旧文件不会同步后续变更。数据库默认保留最近 2000 条完成或跳过记录，未完成任务不受此限制。点击清除图标并确认后，客户端会清除所有已完成和已跳过的记录。此操作只清理数据库记录，不删除视频、字幕或旧版历史。

来源地址写入前会移除用户名、密码、查询参数和片段；YouTube 使用不含查询参数的规范视频 ID 路径。重复检测只保存由脱敏来源或稳定媒体标识生成的 SHA-256 指纹，不保存原始签名链接。错误日志会隐藏常见 Cookie、Authorization、Token 与签名字段。提取码不写入候选、历史或日志。输出文件路径会保留，以便从客户端打开保存目录。应用不会把任务历史上传到服务器。

在 Windows 上，主动勾选“记住提取码”后，PikPak 解析成功或百度网盘确认转存时才会按分享存入当前用户 DPAPI 加密文件。未勾选时不会保存新的提取码；“忘记提取码”可移除该分享已有的保存值。账号密码和 Cookie 不会保存。Linux 和 macOS 没有提取码持久化回退。

媒体去重会保留 `id` 等资源选择参数参与哈希计算，并排除常见临时签名参数，避免不同视频被错误合并；参与计算的参数不会原样写入历史。直链续传目录中的 `metadata.json` 仅保存声明大小和强 ETag 的 SHA-256，不保存网址或提取码。

百度账号登录由独立的 BaiduPCS-Go 连接器处理，桌面客户端不接收账号、密码或 Cookie。连接器会按其自身规则把授权状态保存在 `%APPDATA%\BaiduPCS-Go`；退出账号或删除该目录可清除连接器授权。请勿把该配置目录加入发布包、截图或问题附件。

## 当前限制

- 工具不会导入浏览器 Cookie、登录会话或受保护的用户数据。必须登录后播放的页面可能无法解析。
- 百度网盘分享必须使用用户有权访问的账号完成转存，并占用该账号的网盘空间。连接器不提供超出官方客户端权益的提速，不绕过登录、验证码、限流或会员限制。
- 百度分享链接中的 `#list/path=...` 是网页端路由。本版本把整个分享根目录作为一个批量任务处理，不承诺只下载浏览器当前显示的嵌套子目录。
- BaiduPCS-Go 使用独立的上游实现，可能随百度接口变化而失效；登录或转存被拒绝时，应先在浏览器和官方客户端确认账号及分享状态。
- PikPak 仅支持用户有权访问的公开分享。工具不登录账号、不读取私人网盘、不获取缺失的提取码；出现人机验证时会停止并提示使用浏览器伴侣，不自动绕过验证。
- PikPak 返回的媒体地址通常带有有效期。下载期间失效时客户端会自动刷新并续传；若分享本身失效、人机验证出现或服务器拒绝 Range，请确认分享仍可访问后重新解析同一文件。
- 若服务器声明文件版本或大小发生变化，客户端保留缓存并停止追加；请重新解析并选择新的文件名完整下载。未提供强 ETag 的服务器只能进行范围和大小校验，不能保证识别所有同大小内容替换。旧直链缓存因媒体识别规则修正可能需要重新下载。
- 桌面端自身不执行第三方页面脚本或常驻监听；浏览器伴侣只在用户点击“检测当前页面”时注入隔离扫描，高度动态的网站仍可能需要站点支持或用户提供公开媒体地址。
- 浏览器伴侣只查看页面已经暴露给 DOM/Resource Timing 的资源；跨域受限 iframe、`blob:` MediaSource、隐藏接口和 DRM 播放器可能无法发现。
- 浏览器伴侣当前通过开发者模式安装，尚未提交 Chrome Web Store 或 Edge Add-ons，也暂未支持 Firefox。
- `yt-dlp` 的站点支持会随上游网站变化。遇到解析回归时，先升级 `yt-dlp` 并查看活动日志。
- TLS 指纹兼容只改善普通网页请求，不会自动完成 CAPTCHA 或登录验证；仍显示验证页时，请在浏览器完成验证并通过浏览器伴侣发送已加载媒体。
- YouTube、DASH 以及分离音视频流通常需要系统 PATH 中可访问 `ffmpeg`。
- 未安装 FFmpeg 时会选择无需音视频合并的单文件格式；字幕仍可单独保存，但不能转换或嵌入视频。
- 播放列表和 PikPak 分享不设置媒体数量硬上限；超大列表会完整解析，因此候选加载时间和内存占用会随条目数量增加。
- 重复检测依据稳定媒体标识、脱敏后的媒体地址、已完成记录和目标文件名；同一内容若来自完全不同的镜像地址且文件名也不同，除非执行耗时的整文件内容哈希，否则无法自动判定为同一视频。
- 旧版本已经写入历史且必须依赖查询参数的页面可能无法直接继续；客户端会要求重新粘贴原链接。未保存或已失效的分享提取码需要重新输入。
- 历史任务有媒体指纹时必须精确匹配；只有一个解析结果也不会自动替代原视频。无法匹配时需手动选择，避免下载到原任务的错误文件名下。

## 打包为 exe

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1
```

Windows 构建固定依赖版本和 SHA-256，并校验 BaiduPCS-Go v4.0.2 下载内容。Linux 和 macOS 使用独立的带哈希依赖锁。本次 Windows 和 Linux 使用对应的 GitHub Runner 构建、检查安装产物与测试应用启动。详见[发行维护说明](packaging/README.md)。Windows 构建脚本生成：

```text
dist\UniversalVideoDownloader\UniversalVideoDownloader.exe
dist\UniversalVideoDownloader-v1.4.0-windows-x64.zip
dist\SHA256SUMS-v1.4.0.txt
```

当前版本会把图标和 `yt-dlp` 一起打入 exe。若需要更稳定的 YouTube 音视频合并，请确保系统 PATH 中可访问 `ffmpeg`。

构建还会生成 `UniversalVideoDownloaderBridge.exe`，并把 `browser-extension`、`install_browser_companion.ps1`、`BaiduPCS-Go.exe` 及其 Apache-2.0 许可证放入同一便携目录。

品牌主图位于 `assets/app_brand_v2.png`，Windows 多尺寸图标位于 `assets/app_icon_v2.ico`。旧版图标仍保留在仓库中用于版本追溯。

正式便携包同时包含 `README.md`、`RELEASE_NOTES.md`、`CHANGELOG.md`、`LICENSE` 和 `THIRD_PARTY_NOTICES.md`，并提供独立 SHA-256 校验文件。

下载 Release 后可在 PowerShell 中验证：

```powershell
Get-FileHash .\UniversalVideoDownloader-v1.4.0-windows-x64.zip -Algorithm SHA256
Get-Content .\SHA256SUMS-v1.4.0.txt
```

当前便携 EXE 未使用商业代码签名证书，Windows SmartScreen 可能显示“未知发布者”。请只从本仓库 Release 页面下载并核对 SHA-256；不要从第三方转载站获取可执行文件。

## 测试

Windows 上可运行 `python tools/desktop_ux_smoke.py` 检查真实窗口的默认／最小尺寸、批量选择、队列操作及提取码恢复。该检查仅使用合成条目，不联网、不读取用户历史；`--capture-dir <本地目录>` 可选保存合成截图用于本地审查，截图不作为发布资产。

```powershell
python -m pytest -q
```

测试用例只使用合成页面、合成分享标识、本地 HTTP 服务、示例媒体地址和协议解析样例，不包含真实视频资源、账号、Cookie、Token 或私有站点信息。测试覆盖播放列表解析、断点续传、百度连接器命令隔离与完成态校验、PikPak 公开分享协议、通用网页回退、格式与字幕归一化、质量选择、批量输出规划、浏览器输入白名单、Native Messaging 帧、加密临时收件箱、候选去重、错误分类、历史原子写入、敏感信息脱敏和 UI 事件合并。

## 开源脱敏说明

- 仓库不包含真实下载任务、历史记录、浏览器 Cookie、认证头、账号密码、Token 或个人路径配置。
- 测试和文档使用 `example.com`、`example.test` 等示例域名，不包含真实资源站点链接。
- 项目只保留通用协议解析、下载调度、断点续传和桌面 UI 功能。
- Release 流水线拒绝本机用户目录、凭据样式文本、照片归档数据、意外截图和未批准图片；公开 Release 只发布声明的安装包、Windows 便携 ZIP 与 SHA-256 文件。
- 不提供规避 DRM、破解付费访问、绕过登录授权或批量侵权分发的能力。

## 合规声明

本项目仅用于学术研究、协议学习、个人合法备份和软件工程练习。使用者必须自行确认下载行为符合当地法律法规、网站服务条款和版权授权范围。项目作者不鼓励、不支持、不承担任何未经授权下载、传播、商用或侵犯著作权行为产生的责任。

## License

本项目使用 [Academic Research and Non-Commercial Use License](LICENSE)。该许可证允许学术研究、技术学习和个人合法备份场景使用，不允许未经授权的商业用途、侵权用途或 DRM/访问控制绕过用途。
