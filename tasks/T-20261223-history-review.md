---
id: T-20261223-history-review
risk: R1
state: AcceptancePassed
scope_in: ["tasks/T-20261223-history-review.md", "tasks/T-20261213-history-delete.md", "tasks/T-20261220-desktop-mouse.md", "desktop_ui.py", "download_store.py", "m3u8_desktop_app.py", "tests/test_desktop_ui.py", "tests/test_download_store.py", "README.md"]
owning_chat: codex-20261223-history-review
heartbeat: 2026-12-23T20:08
acceptance: {status: passed, build_exit: 0, smoke_exit: 0, evidence: ".vemo/run/T-20261223-history-review-20261223-200740.log"}
judge: {required: false, verdict: null}
approved_commands: ["Commit and push reviewed changes on codex/history-delete, create a PR and merge to main after successful checks"]
---

## Plan

Review the two completed local tasks as one change. Check stable pointer targets, history confirmation and queue safety, fix regressions, and verify the combined patch before pushing the PR. No packaging or user data operations.

## Acceptance

- Isolation tests prove that stale records, live queues and selection changes cannot redirect confirmed deletion.
- Run native UI tests, the full verification suite, lint, diff and sensitive content checks.
- Check the PR against its reviewed head and merge only after checks pass.

## Execution Log

- R1 integration of completed local history and mouse tasks. Their ownership is unchanged.
- Reproduced bottom-row button cancellation and stale deletion with isolated fixtures. Defer selection until release, recheck selection after confirmation, compare complete normalized snapshots and guard active queues across windows without changing the journal schema.
- Verified 469 tests passed and one symlink test skipped due to local Windows permissions. Ruff and application smoke test passed. Native platform builds are checked separately on the PR.
