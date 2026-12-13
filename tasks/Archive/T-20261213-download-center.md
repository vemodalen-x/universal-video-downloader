---
id: T-20261213-download-center
risk: R1
state: Archived
scope_in: ["tasks/T-20261213-download-center.md", "download_store.py", "download_queue.py", "m3u8_desktop_app.py", "m3u8_core.py", "tests/test_download_store.py", "tests/test_download_queue.py", "tests/test_desktop_app.py", "tests/test_m3u8_core.py", "README.md", "CHANGELOG.md"]
owning_chat: codex-20261213-download-center
heartbeat: 2026-12-13
acceptance: {status: passed, build_exit: 0, smoke_exit: 0, evidence: ".vemo/run/T-20261213-download-center-20261213-162809.log"}
judge: {required: false, verdict: null}
approved_commands: []
---

## Goal and Scope (In/Out)
Implement the first download-center refactor after PR #15: preserve existing queues across restarts,
restore selected or filtered unfinished items in enqueue order, and repair native HLS sidecars.
Preserve existing providers, resume caches and credential boundaries. No release, signing changes,
new UI toolkit, external service or changes to other working copies.

## Plan
Add a local SQLite task repository with one-time, non-destructive legacy import. Extract serial
dispatch/retry and source recovery from the Tk shell. Connect history actions and subtitle-specific
outcomes. Verify with isolated data and offline fake providers, then document behavior and limits.

## Pass/Fail Criteria
- Correctness: after restart restore the same IDs, targets, order and preferences for recoverable
  records, skip completed output, and continue after an unavailable source. Cover 1000 entries.
- Security: persisted metadata contains no source query credentials; never overwrite an existing video.
- Correctness: a failed VTT can be retried without running the video backend.
- Build: compile and full pytest via verify-run, Ruff, smoke launch and diff check exit zero.

## Execution Log
- 2026-12-13: Self-check confirmed the recorded acceptance log. Integration verification continues in T-20261213-windows-trial.
- 2026-12-13 New task on a clean main checkout (578df78); historic release tasks not taken over.
- Read audit: app queue, history persistence, HLS output, share-code store and desktop/core tests.
- Implemented SQLite migration, serial dispatch, filtered and selected recovery and HLS sidecar-only retries.
- Added isolated regression tests, including 1000 tasks, credential boundaries and output collisions.
- Updated README and the Unreleased changelog. Local Tk toolbar geometry checked at 1040 x 720.
- Comment status: pending user review for changed functions in the store, scheduler, application and core.

## Acceptance
- RCA-inline: initial full run found two HLS interrupted-write cases that intentionally replaced an
  older output. Made replacement explicit in the core API and its regression test. Normal desktop
  transfers and all history retries keep no-overwrite defaults. Collision and recovery cases passed.
- PASS: verify-run compiled the application and ran the full suite (418 passed, 1 skipped). The
  Windows host did not permit the symlink test in test_verify_release_package.py:102.
- PASS: standalone compileall including both new modules, Ruff over touched Python, desktop
  --smoke-test, and git diff --check. Native installer rebuild and live-site downloads out of scope.
