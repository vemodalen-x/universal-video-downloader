# Desktop Release

Open a PR to build installable previews on Windows x64 and Ubuntu 22.04 x64. For v1.4.0, v1.4.1, v1.4.2 and v2.0.0 these are the only two targets. Other versions also require macOS 15 (arm64 and Intel). PR previews do not receive signing credentials and are not public Releases.

The Windows client reads the version from the bundled companion. Other platforms embed only its manifest as version metadata, not the Windows connector. The desktop startup smoke test fails when no valid version is available.

After approval, verified tests, and merge, a version tag on the current main commit triggers the release workflow. The tag must match the extension and product version. All selected native packages must pass. `tools/release_plan.py` defines both the builder matrix and the exact asset inventory. The publish job rejects missing or extra files, creates and verifies SHA-256 checksums, and attests the assets.

Restrict `desktop-signing` and `desktop-publish` to approved tags and require reviewers. Keep self-review disabled for signing. This single-maintainer repository allows its sole designated reviewer to approve their own `desktop-publish` deployment. Revisit that exception before adding collaborators. Protect version tags against unauthorized creation, update and deletion.

Mac tag builds require a Developer ID Application certificate and notarization. Add the following as secrets of `desktop-signing` only, not repository-wide. Do not commit credentials or paste them into issues or chats:

- `MACOS_CERTIFICATE_P12`: base64-encoded Developer ID Application identity (including its private key).
- `MACOS_CERTIFICATE_PASSWORD`: password used to export the identity.
- `MACOS_SIGNING_IDENTITY`: Developer ID Application identity name.
- `MACOS_APPLE_ID`, `MACOS_TEAM_ID`, `MACOS_APP_PASSWORD`: notarization credentials for the developer team.

No LNK, installer logs, media, history, private paths or screenshots are uploaded. Only the declared installer/portable assets and the checksum are published. No registration or account login occurs during installer smoke tests.

The append-only governance ledger is needed in Git for review verification, not in user downloads. Check that the tagged ZIP and tar source archives exclude the root `.vemo` directory via `.gitattributes`. This export rule does not change clones or earlier commits.
