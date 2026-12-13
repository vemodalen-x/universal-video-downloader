# Universal Video Downloader v1.4.0 (Windows preview)

This branch is a local trial, not a published release. Close the previous version first.
Run `UniversalVideoDownloader-v1.4.0-windows-x64-setup.exe` as the current user.
The installer is not Authenticode-signed. A new task library opens at launch.
Use **新建下载** to add media, or select unfinished tasks and resume them in order.
Subtitle-only retries require the original video at its saved location.

On first start, the app imports the legacy JSON history into SQLite and keeps the
original and backup intact. If import fails, repair the old history and restart.
The old and new versions do not synchronize subsequent changes. Do not run them
against the same outputs at the same time.

## Previous version: v1.3.0

### Install

| Platform | Artifact | Install |
| --- | --- | --- |
| Windows 10 / 11 x64 | `*-windows-x64-setup.exe` | Run the per-user installer. The uninstaller keeps downloads and history. |
| Windows 10 / 11 x64 | `*-windows-x64.zip` | Extract the whole folder and run `UniversalVideoDownloader.exe`. |
| Ubuntu 22.04+ / Debian 12+ (amd64 desktop) | `*-linux-amd64.deb` | Install with `sudo apt install ./UniversalVideoDownloader-v1.3.0-linux-amd64.deb`. Launch from the app menu. |
| macOS 15+ Apple Silicon or Intel | `*-macos-arm64.dmg` or `*-macos-x86_64.dmg` | Open the notarized image and drag the app to Applications. |

Check `SHA256SUMS-v1.3.0.txt` before installing. Windows builds are not Authenticode-signed and may show an unknown-publisher warning. FFmpeg on PATH is optional, but required for workflows that merge independent tracks or embed subtitles.

### Changes

- More reliable HTTP range validation, cached HLS resume, and sequential retries; before reusing verified segments, the downloader confirms the rendition and layout.
- Browser handoff keeps the original page as task history. Available public WebVTT captions can be saved separately.
- On Windows, verified cloud-share codes can be remembered by share using current-user DPAPI. Account passwords and cookies are not collected. Earlier builds did not preserve codes.
- Windows-only features: Chrome/Edge native companion, bundled Baidu Netdisk connector, and encrypted share-code memory. Linux and macOS support the core downloader and manual PikPak share-code entry.

Packages contain only application/runtime files and public documentation. No screenshots, media, task history, user paths, credentials, or browser profiles. This project is for non-commercial academic research, technical learning and authorized personal backup only. Do not bypass DRM or access restrictions or redistribute media without authorization.
