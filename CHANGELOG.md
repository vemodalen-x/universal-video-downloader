# Changelog

## v3.0.0 (local preview)

- Import public links together, inspect candidates, retry failed sources individually and append selections to a running queue.
- Search named and legacy batches, reopen their tasks and resume eligible items without releasing manual holds.
- Recheck duplicate outputs and live reservations before dispatch. No database migration or automatic downloads on startup.

## v2.5.0 (local preview)

- v2.5: group actionable failures, undo the last journal deletion and minimize individual Windows projects to the tray.
- v2.4: preview destinations and conflicts, group by date and host or transfer type, and avoid duplicate output names in large batches.
- v2.3: filter by duration, maximum available resolution and exclusions. Preserve drafts on browser handoff.
- v2.2: persist queue priorities and manual pauses, check local disk availability and adapt new admissions to source failures.
- v2.1.1: share recovery discovery by source without blocking unrelated sources on network I/O.

## v2.1.0 (development)

- Schedule 1 to 6 simultaneous files across projects with per-file cancellation, priority and retries.
- Add batches from the task center, see transfer speeds, reorder waiting items and pause supported downloads together.
- Share the direct, HLS and caption byte budget while retaining per-file controls and existing journals.

## v2.0.0

- v1.5 milestone: bounded link rediscovery and read-only checks of completed files.
- v1.6 milestone: media filters, track details and opt-in still previews.
- v1.7 milestone: delayed starts, archive planning, ordering and transfer limits.
- v1.8 milestone: desktop preferences, light/dark themes and manual release checks.
- v2.0 integration: selected-task inspector, shared planning services and lower navigation repaint cost.

Includes Windows x64 setup and portable builds, the Linux amd64 DEB and SHA-256 checksums. Older generic HTTP and HLS tasks need manual selection when their identity cannot be verified. Existing records, media and caches are retained.

## v1.4.2

- Defer the active transfer and continue with the next item. Retry deferred tasks later using available resume data.
- View the current queue or reopen the original batch from history. Scope filtering, retries and record cleanup to visible results.
- Confirm whole-queue stops and ignore stale controls after a queue or transfer changes.
- Publish Windows x64 setup and portable builds, a Linux amd64 DEB and the SHA-256 inventory.

## v1.4.1

- Make task buttons act on release, preserve multi-selection and open completed local media on double-click.
- Add context menus for tasks, media results and input fields. Protect active queues and reject stale or redirected history deletions.
- Preserve local media, captions and resume caches when removing confirmed records. Exclude queue locks from the release inputs.
- Target Windows x64 and Linux amd64, with a portable Windows build and SHA-256 manifest.

## v1.4.0

- Prepare a Windows x64 installer and portable ZIP, Linux amd64 DEB, and SHA-256 manifest. No macOS package in this version.

- Open the task library first, with a status sidebar, searchable virtualized rows, inline actions and a shared transfer bar.
- Show output preferences before analysis and media choices only after discovery. Respect reduced motion when changing views.
- Bundle local Lucide icons and their license. Reject SQLite task histories and related sidecars in release scans.

- Import legacy task history once into a local SQLite journal, retaining the original JSON and backup. Roll back failed imports for retry.
- Retry transient discovery errors per item, refresh search scope on paste and reject incomplete historic copies during duplicate checks.
- Resume selected or filtered unfinished tasks in enqueue order, including after a restart. Keep per-task settings and isolate share credentials by source.
- Retry missing native HLS WebVTT sidecars without downloading the video again. Preserve files that appear during a native HLS or direct download.

## v1.3.0

### Desktop Release

- Added a per-user Windows installer, a Debian-format Linux desktop package, and notarized macOS disk images for both CPU architectures.
- Added native installer smoke tests and a single checksum inventory. Tag builds publish only after every platform passes.
- Added current-user encrypted share-code recall on Windows, verified HLS cache recovery, and separate WebVTT captions from supported players.

### Added

- Debounced media search and natural title sorting, with visible selection order used for serial downloads.
- Atomic pre-registration of every queued output and a same-session unfinished-queue retry action that preserves paths and record IDs.
- Queued/unfinished history filters; unfinished records are retained independently of the completed-history limit.
- Bounded progress transitions, explicit busy phases and a reduced-motion preference for the current session.

- Baidu Netdisk `/s/` share recognition and complete-share batch downloads through a user-authorized BaiduPCS-Go connector.
- A dedicated Baidu connector login action that opens an isolated console without exposing account input to the desktop process.
- Hash-pinned BaiduPCS-Go v4.0.2 packaging, executable integrity verification, and bundled Apache-2.0 license text.
- PikPak public-share discovery with optional extraction codes, cycle-safe nested-folder traversal, video metadata, and direct-media candidate mapping.
- A masked desktop extraction-code field that remains only for the active queue, is cleared when the queue ends, and is never stored in candidates, history, or logs.
- Actionable PikPak errors for missing or invalid extraction codes, unavailable shares, and browser verification requirements.
- Browser TLS impersonation support for yt-dlp generic webpage discovery through the packaged curl_cffi transport.

### Improved

- Unknown-size transfers no longer display a fabricated completion percentage; pause, stop and terminal events cancel progress motion.
- Pending queue entries survive stop/restart, and failure to persist the queue prevents download startup.

- Isolate HLS partial-export completion/errors from the queue lifecycle, capture the requested job, and block duplicate export requests.
- Reject empty HLS exports and zero-byte segments during final assembly; serialize partial/final output with cache cleanup and clean unique temporary output files after failed exports.
- Reset progress and controls between queue items, and show an accurate stopped-queue summary.
- Open provider-specific history directories without creating missing folders, fall back to an existing parent, and show selected task errors in the history view.
- Keep logs read-only and bounded to 2000 lines, preserve manual reading position, and redact entire authorization/cookie headers instead of only their first token.

- Invalidate old media and source-specific credentials when the input link changes; ignore late results and block overlapping analysis/download starts.
- Add explicit select-all and deselect actions with keyboard support, accurate selection counts, disabled empty-selection downloads, and clear per-title batch naming.
- Preserve custom filenames across duplicate Tk selection events, including automatic history continuation into the original output path.
- Move advanced settings to a compact native window; automatically reveal and focus extraction-code recovery, validate concurrency and empty output directories, and disable unsupported settings.
- Rebalance the desktop layout so download, pause, stop, and progress controls remain visible at the default and minimum window sizes. Add a synthetic native-window smoke command with optional local-only captures.

- Direct-media continuation now uses validated bounded byte ranges instead of open-ended ranges, allowing recovery from CDNs that require an explicit end offset and complete `200` responses when Range is ignored.
- Reject empty/nonmedia responses, compressed range bodies, overlong bodies, changing declared lengths, and changed strong ETags before publishing a direct download. Resume metadata stores only size and a hashed ETag across restarts.
- Preserve resource query selectors in media identity while excluding common signatures, so different videos sharing an endpoint are not silently dropped.
- History retry requires the recorded media fingerprint when present and never selects an unrelated sole candidate automatically.
- Restore native queue pause controls, prevent stale job events from replacing the active job, and honor cancellation during job preparation.
- Keep final progress events ordered between queue items; completion now records the actual output path and byte count and clears resolved errors.
- Refresh only changed history rows, preserving selection and scroll; batch segment repainting once per changed block.
- Serialize history transactions across processes and recover structurally invalid JSON from a valid backup without overwriting that backup.
- Reject PikPak refreshes that change the file identity or media type instead of saving an HLS manifest as a video.
- Direct-media continuation keeps requesting bounded chunks when a valid `206` response omits the total size, and publishes only after the server explicitly confirms the final byte.
- Local history retains up to 2000 completed tasks plus all unfinished tasks, and can recover from a valid atomic backup if the primary JSON file is interrupted or corrupted.
- Failed, stopped, and interrupted history records can now re-analyze their privacy-safe source, match the original media, reuse the same task/output identity, and continue from local recovery data.
- Native HLS retries now use a stable media cache key and adopt compatible URL-keyed legacy caches when temporary playlist signatures change.
- Newly recorded YouTube tasks keep a query-free canonical video-ID path so history retry does not persist signed or unrelated query parameters.
- Existing filenames in the selected save folder are now always excluded before queue startup; the desktop client reports skipped items and never offers to overwrite or create numbered duplicates.
- Added privacy-preserving duplicate detection with stable SHA-256 media identities and in-batch deduplication.
- Removed the 50-item media cap and the PikPak traversal count/depth/page caps, so supported playlists and shares expose every discovered video while retaining folder and pagination cycle protection.
- Baidu share tasks require connector-confirmed transfer and download completion; newly created `.part`, `.download`, `.tmp`, or `.temp` files prevent false completion and keep the task retryable.
- Baidu downloads use the same serial queue policy as other sources, retrying the current share up to three times before continuing.
- PikPak direct media now uses bounded HTTP `.part` retries and refreshes expired temporary URLs by stable file ID without persisting extraction codes; shared HLS media uses the native playlist downloader.
- Direct downloads keep partial bytes in an internal recovery cache across connection drops, rejected ranges, and explicit stops, and only publish the final file after validated byte completion.
- Multi-file queues remain strictly serial but continue after an item exhausts its retries, preserving that item's internal resume cache while processing the rest of the selection.
- Retryable batch items receive up to three queue-level attempts with cancellation-aware backoff and visible attempt status before the queue advances; permanent errors skip redundant retries.
- Anonymous token refresh is bounded to one retry; interactive verification is handed back to the user instead of being automated.
- Generic webpage metadata discovery and download now share the same scoped impersonation settings, without forcing impersonation on native direct/HLS requests.

### Tests

- Added synthetic coverage for Baidu route isolation, argument-list connector execution, extraction-code redaction, incomplete-file rejection, package binary integrity, protected PikPak shares, nested video discovery, metadata normalization, anonymous token refresh, stable-file URL refresh, dropped-stream continuation, rejected-range preservation, verification refusal, desktop argument forwarding, and presentation labels.

## v1.2.0 - 2026-07-14

Browser companion and native HLS compatibility update.

### Added

- Chrome/Edge active-tab companion for explicit, on-demand detection of public HLS, DASH, and direct-video resources.
- Native Messaging bridge with strict message schemas, HTTP(S)-only URL validation, and credential-bearing field rejection.
- AES-GCM encrypted browser inbox capped at 20 entries and 15 minutes, with Windows DPAPI protection for its local key.
- Current-user registration script for Chrome and Edge native messaging hosts.
- Quality presets for best available, 1080p maximum, 720p maximum, and smaller-file downloads.
- Playlist and multi-video expansion with up to 50 visible entries, multi-selection, select-all, and sequential queue execution.
- Normalized format metadata for resolution, frame rate, dynamic range, codecs, bitrate, estimated size, and protocol.
- Manual and automatic subtitle discovery, language selection, SRT/VTT/ASS output, and optional FFmpeg embedding.
- FFmpeg capability detection with single-file format fallback when merging is unavailable.

### Improved

- Redesigned the desktop analysis and history workflow with visible state, candidate counts, empty states, history search/status filters, and focused keyboard actions.
- Native HLS now supports `EXT-X-BYTERANGE` media and initialization ranges, validates exact `206 Content-Range` responses, and resumes partial range segments without requesting bytes outside the declared interval.
- Desktop client now consumes browser candidates through the existing Referer-aware analysis workflow without opening a localhost network service.
- Portable builds now include the native host executable, unpacked extension, and registration script.
- Every queued item receives an independent history record and collision-safe output path.
- A failed queue item no longer prevents remaining selected entries from downloading.
- Media selection now distinguishes playlist titles while keeping detailed stream metadata in a dedicated view.
- Added hash-locked Windows release dependencies, an isolated build environment, commit-pinned GitHub Actions, automatic portable ZIP/SHA-256 generation, source/package privacy scanning, artifact provenance attestation, and tag-driven GitHub Release publishing.

### Tests

- Added coverage for browser message validation, encrypted one-time handoff, expiry and queue limits, native-message framing, least-privilege extension permissions, and stable extension identity.
- Added native HLS byte-range parser, initialization-range, strict `Content-Range`, ignored-range, and within-range continuation coverage.
- Added coverage for bounded quality selectors, subtitle postprocessors, no-FFmpeg behavior, playlist normalization, media metadata, and duplicate batch filenames.
- Added negative release scans for embedded local user paths, credential markers, screenshots, unapproved images, unsafe ZIP aliases, and private/transient files.

## v1.1.0 - 2026-07-11

Commercial workflow and reliability update.

### Added

- Windows file and product version metadata for v1.1.0 release builds.
- Portable-package documentation, license files, third-party notices, and SHA-256 release checksum.
- Generic webpage fallback through yt-dlp when static HTML and script discovery find no media.
- Persistent local task history with interrupted-session restoration and completed-task cleanup.
- Actionable error categories for timeouts, access denial, missing resources, rate limiting, server errors, dependencies, permissions, and disk space.
- Human-readable candidate columns for quality, format, protocol, duration, bitrate, and origin.
- Inline success, warning, and error notices that do not interrupt the workflow with completion dialogs.

### Improved

- Replaced the demo-style icon with a professional v2 brand mark designed for clear recognition at Windows taskbar and shortcut sizes.
- Integrated the v2 mark across the application header, window icon, packaged executable, and desktop shortcut.
- Shared HTTP retry policy with bounded backoff and `Retry-After` handling for transient responses.
- Hardened Range continuation with identity encoding, `Content-Range` start validation, and incomplete-response detection.
- Signed URLs, credentials, query parameters, and common authorization fields are redacted before logging or persistence.
- Candidate results are deduplicated by stable media identity and sorted by quality.
- Progress and segment events are coalesced to a 10 Hz UI refresh budget.
- HLS byte accounting is incremental instead of repeatedly scanning every downloaded segment.
- Segment visualization is capped at 160 aggregate blocks for stable rendering on long playlists.
- Download speed uses smoothing and now includes estimated remaining time.
- Desktop layout now keeps all primary controls visible at the 1040x720 minimum window size.

### Tests

- Added coverage for history round trips and malformed records, event coalescing, URL redaction, error mapping, generic yt-dlp fallback, candidate deduplication, output collision handling, and presentation labels.

## v1.0.0 - 2026-07-05

Initial major release.

### Added

- Windows desktop client with a redesigned universal video downloader workflow.
- HLS/m3u8 discovery from page HTML and linked scripts.
- HLS master playlist parsing, best-quality selection, segment download, pause/resume/stop, and cache-based continuation.
- HLS AES-128 segment decryption for common non-DRM playlists.
- Direct video link detection for mp4, webm, mov, mkv, m4v, flv, avi, and wmv.
- Direct HTTP download continuation through `.part` files and Range requests.
- YouTube metadata discovery and download support through `yt-dlp`.
- PyInstaller build script with bundled app icon and yt-dlp collection.
- Public README with installation, usage, supported formats, limitations, privacy/desensitization notes, and compliance statement.
- Unit tests for playlist parsing, m3u8 discovery, direct video discovery, YouTube discovery, and direct download continuation.

### Compliance

- No real third-party video URLs, credentials, cookies, tokens, or private site adapters are included in the repository.
- DRM bypass, paid-access bypass, and unauthorized commercial use are explicitly out of scope.
