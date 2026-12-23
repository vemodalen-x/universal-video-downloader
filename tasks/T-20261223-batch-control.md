---
id: T-20261223-batch-control
risk: R1
state: AcceptancePassed
scope_in: ["tasks/T-20261223-batch-control.md", "m3u8_desktop_app.py", "download_queue.py", "desktop_ui.py", "tests/test_desktop_app.py", "tests/test_desktop_ui.py", "tests/test_download_queue.py", "tests/conftest.py", "tools/desktop_ux_smoke.py", "README.md", "build/batch-control/**"]
owning_chat: codex-20261223-batch-control
heartbeat: 2026-12-23T22:35
acceptance: {status: passed, build_exit: 0, smoke_exit: 0, evidence: ".vemo/run/T-20261223-batch-control-20261223-223401.log"}
judge: {required: false, verdict: null}
approved_commands: ["Run offline verification, commit and push the reviewed task, merge via PR, build and verify a Windows installer, update the local client and desktop shortcut"]
---

## Plan

Make long serial downloads easier to manage. Support deferring the active item without stopping the queue, and inspecting the current or an original batch by stable task ID. Preserve recovery, privacy and deletion protections.

## Pass/Fail Criteria

- Deferral targets the original ready job, preserves partial work for retry and lets the next item run. Completion and explicit queue stop take priority over deferral.
- Search, status filtering, retry and confirmed removal in batch view never target another batch. Leaving the view clears hidden selection.
- Confirm full-queue stops from the batch controls. Verify with isolated UI, queue and offline transfer tests, lint and full verification.

## Execution Log

- Started from main after the v1.4.1 tag. No changes to the release, its review policy, installed client, or runtime data.
- The documented native UX smoke still expected the former single-screen layout. Include this R1 check in scope to exercise actual pages and the batch toolbar.
- Added ID-scoped batch views, per-attempt deferral, explicit full stop confirmation and compatible history labels. Reproduced a pause and deferral at 512 KiB with a local HTTP fixture, completed the next file and verified an exact range resume and final bytes.
- Native desktop UX smoke passed using 125 synthetic entries at 1220x840 and 1040x720.
- Vemo verify-run passed (compileall and 488 tests, 1 skipped: symlink creation unavailable on this Windows host). Ruff, isolated app startup and git diff whitespace checks passed. No live provider or release binary verification in this iteration.
- Follow-up review requested before PR merge and local Windows upgrade. Keep public release settings and version metadata unchanged. Check delayed callbacks, stale stop menus and empty batch search results.
- Reproduced and fixed three regressions: stale menus when a new queue is preparing, control events delivered to the next item, and clearing an empty search leaving the current batch. Five targeted UI cases passed after the fixes.
- Final verification: 490 tests passed, 1 skipped (symlink creation unavailable). Ruff and native UI smoke checks passed. Windows build and local installation follow PR checks and merge.
