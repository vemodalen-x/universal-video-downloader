---
id: T-20261231-parallel-projects
risk: R1
state: AcceptancePassed
scope_in: ["tasks/T-20261231-parallel-projects.md","m3u8_desktop_app.py","m3u8_core.py","desktop_services.py","tests/test_desktop_ui.py","tests/test_parallel_projects.py","README.md","build/parallel-projects/**"]
approved_commands: ["Review, fix, commit and push project concurrency, open a PR and merge into main after checks", "Rebuild Windows installer and update the local client and desktop shortcut only while idle, with private rollback backup; never interrupt downloads"]
owning_chat: codex-20261231-parallel-projects
heartbeat: 2026-12-31T19:36
acceptance: {status: passed, build_exit: 0, smoke_exit: 0, evidence: ".vemo/run/T-20261231-parallel-projects-20261231-193623.log"}
judge: {required: false, verdict: null, violations: []}
---

## Goal and scope

Allow multiple download projects from the busy task center. Each project has its own native window and serial queue in the same Tk interpreter. Preserve the journal, retry, schedule and resume formats. Deliver through a reviewed PR and a local Windows upgrade only when idle. No change to installer rules, version or release policy.

## Pass/Fail Criteria

- Correctness: two real offline transfers overlap; independent controls, shared history and output reservations survive switching and closing one window.
- Quality: a pasted HTTP(S) address can be transferred from search to a new editor without submitting it. Retain ordinary filtering and prevent credential inheritance.
- Safety: cover same-media and same-target conflicts, queue ownership, recovery, stop and deletion. Use synthetic fixtures only.
- Build: focused UI tests, full application verification, Ruff and desktop smoke.

## Execution Log

- Started from the published v2.0.0 tree. No takeover. Inspected application shell, history, queue, theme, output planning and existing UI tests.
- 18:57 Reproduced the disabled action. The new native-window tests initially failed on the disabled button.
- 19:03 Fixed the single-window fallback after the first full suite exposed two partial-controller regressions. All 139 targeted application and project tests passed.
- 19:05 All 27 project and desktop UI cases passed, including two simultaneous real local transfers and independent pause/resume. Isolated root-close, third project, scheduled sibling and last-close smoke passed at 1040x720. Native UX smoke also passed at 1220x840. Ruff and diff checks passed.
- Local Windows preview only under build/parallel-projects; no external install, shortcut, commit, push or release requested.
- 19:06 Application verify-run passed with 731 passed and 1 skipped. PyInstaller local preview startup from unrelated cwd passed. Package scan passed for 1086 entries; scanned 157 tracked and two new source/task files.

- 19:30 Follow-up requested: review, iterate, integrate, rebuild and update without stopping transfers. Independent lifecycle and storage reviews identified output collisions, connector interference, early lock release, interrupted-row projection and root timer lifetime. Previous local trial evidence: .vemo/run/T-20261231-parallel-projects-20261231-190546.log.
- 19:36 Reproduced nine failures, fixed connector serialization, file and folder ownership, export publication, journal projection and lifecycle. Follow-up review found shared subtitle names; reserved templated outputs including subtitle-only recovery. All 18 project tests and Ruff passed. Both live close orders, cancel-close and independent pause used local HTTP and isolated journals. Desktop UX smoke passed at 1040x720 and 1220x840.

- 19:37 Full verification: compile succeeded, 744 passed and 1 skipped. No live account or remote media used.

## Conclusion

Accepted for PR checks. Independent projects are scoped to one running client. Keep the installed client untouched until the merged tree matches the tested build, the local app is idle and a rollback copy exists. No tag or public release.
