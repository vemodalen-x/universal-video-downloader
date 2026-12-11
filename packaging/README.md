# Desktop Release

Open a PR to build installable previews on Windows x64, Ubuntu 22.04 x64 and macOS 15 (arm64 and Intel). PR previews do not receive signing credentials and are not public Releases.

After approval, verified tests, and merge, a version tag on the current main commit triggers the release workflow. All native packages must pass; the publish job checks the asset inventory, creates SHA-256 checksums, and attests the assets.

Mac tag builds require a Developer ID Application certificate and notarization. Create GitHub Actions environments `desktop-signing` and `desktop-publish`; restrict both to version tags and add required reviewers, with self-review disabled. Protect version tags against unauthorized creation, update and deletion. Add the following as secrets of `desktop-signing` only, not repository-wide. Do not commit credentials or paste them into issues or chats:

- `MACOS_CERTIFICATE_P12`: base64-encoded Developer ID Application identity (including its private key).
- `MACOS_CERTIFICATE_PASSWORD`: password used to export the identity.
- `MACOS_SIGNING_IDENTITY`: Developer ID Application identity name.
- `MACOS_APPLE_ID`, `MACOS_TEAM_ID`, `MACOS_APP_PASSWORD`: notarization credentials for the developer team.

No LNK, installer logs, media, history, private paths or screenshots are uploaded. Only the declared installer/portable assets and the checksum are published. No registration or account login occurs during installer smoke tests.
