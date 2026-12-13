---
id: T-20261213-windows-trial
risk: R1
state: Archived
scope_in: ["CHANGELOG.md","README.md","UniversalVideoDownloader.spec","m3u8_core.py","m3u8_desktop_app.py","tests/test_desktop_app.py","tests/test_m3u8_core.py","tests/test_verify_release_package.py","tools/verify_release_package.py","assets/LUCIDE-LICENSE.txt","assets/desktop_ui.png","desktop_ui.py","download_queue.py","download_store.py","tasks/T-20261213-download-center.md","tasks/T-20261213-task-workspace.md","tests/conftest.py","tests/test_desktop_ui.py","tests/test_download_queue.py","tests/test_download_store.py","tools/render_desktop_ui.cjs","tasks/T-20261213-windows-trial.md","tasks/Archive/T-20261213-download-center.md","tasks/Archive/T-20261213-task-workspace.md","assets/version_info.txt","assets/bridge_version_info.txt","browser_extension/manifest.json","RELEASE_NOTES.md","THIRD_PARTY_NOTICES.md","build/**","dist/**"]
owning_chat: codex-20261213-windows-trial
heartbeat: 2026-12-13
acceptance: {status: passed, build_exit: 0, smoke_exit: 0, evidence: ".vemo/run/T-20261213-windows-trial-20261213-170330.log"}
judge: {required: false, verdict: null}
approved_commands: ["Build and install the local Windows trial, back up and update only its desktop shortcut", "Commit and push the reviewed feature branch to origin"]
---

## Scope and Plan
1. Review the download center and task workspace together, including persistence and recovery.
2. Test and fix regressions in retry, duplicate detection, selection and interaction.
3. Build the Windows trial from pinned dependencies. Verify packaging and installation.
4. Commit and push the validated feature branch; back up and repoint the existing shortcut.

## Acceptance
- Recovery is scoped to the intended media and current filter. Preserve existing files.
- Compile, lint, full offline tests, smoke checks, diff and package scans pass.
- Installed app matches the verified build and the desktop shortcut points at that app.
- No main branch update, tag, public release, private user data or personal screenshots.

## Execution Log
- 2026-12-13: Self-check confirmed 439 passing tests, one restricted symlink skip and installed payload verification.
  Trial pushed as dbe3d2d. T-20261213-release-140 now covers the complete PR diff and release checks.
- 2026-12-13: R1 integration review on the existing feature branch following both accepted phases.
- User requested review, fixes, commit, push, Windows installer and desktop trial. Keep portable app intact.
- Prior phases archived after confirming their passing receipts (418 and 430 passed respectively, one skipped each).
- RCA-inline: reproduced seven recovery and filter failures and three persistence failures before fixing them.
- Rechecked retry scoping, cancellation, subtitle-only jobs, local duplicate detection, filter updates and import rollback.
- Windows build metadata identifies the preview as 1.4.0, without a tag or release.


- RCA-inline: removed shared retry-ID state after the first full run exposed a new dependency during duplicate detection.
- Acceptance: 439 passed, one skipped (symlink creation not permitted). Compileall, Ruff, smoke and staged diff checks passed.
- Built with hash-locked dependencies. Source and ZIP privacy scans passed; 1,086 installed files match the scanned ZIP.
- Verified per-user install, desktop shortcut backup, updated target and smoke exit 0. No live user history opened.

## Conclusion
Accepted. Continue with the requested feature-branch commit and push. No public release or tag.
Risk: local unsigned Windows trial only; live services and other platforms were not revalidated.
Next: user trial of the installed build. The older portable client remains available for rollback.
