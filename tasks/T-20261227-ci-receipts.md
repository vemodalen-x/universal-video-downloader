---
id: T-20261227-ci-receipts
risk: R2
state: AcceptancePassed
scope_in: ["tasks/T-20261227-ci-receipts.md",".vemo/judge.jsonl","enforcement/validators/task_state.py","eval/run.py"]
owning_chat: codex-20261227-ci-receipts
heartbeat: 2026-12-27T14:53
acceptance: {status: passed, build_exit: 0, smoke_exit: 0, evidence: ".vemo/run/T-20261227-ci-receipts-20261227-145300.log"}
judge:
  required: true
  verdict: pass
  violations: []
  evidence_checked: ["Correctness: staged vs f3acf6d", "eval/run.py:686 real pre-push", "eval/out/report.json 92/92", ".vemo/run/T-20261227-ci-receipts-20261227-145300.log 0/0", "selfcheck, range negatives and privacy 157 passed", "Safety: f3acf6d staged scope 4/4; eval/run.py:686 real pre-push; eval/out/report.json 92/92; enforcement/validators/task_state.py:569 high/frontier; privacy 157; .vemo/run/T-20261227-ci-receipts-20261227-145300.log 0/0"]
  confidence: high
approved_commands: ["Repair multi-task CI receipts, obtain two fresh independent judgments and push the fix to PR 21", "Continue the approved release task only after the latest complete CI passes"]
---

## Plan

The user approved this R2 fix and commit message: Bind CI verification to all tasks in the reviewed change range. CI runs one project-wide build and smoke test, but its single-task receipt currently rejects an accepted sibling. Bind CI verification to the resolved Git comparison, checked-out commit and exact changed live tasks. Preserve the local session path, existing per-task gates and independent reviews. Do not edit release policies or workflows.

## Pass/Fail Criteria

- Run a real two-task Git fixture, verify both tasks through the push hook and reject missing tasks, wrong ranges, stale HEAD and failed builds. Preserve the single-task checks.
- Run selfcheck, full conformance, application verification, and staged privacy checks. Require two independent passes before pushing. Rerun native and governance CI before merge.

## Execution Log

- 14:50 Reproduced receipt-task-mismatch on the two accepted tasks at f3acf6d in PR 21. Original records and unrelated local task files remain untouched.
- 14:51 Before the fix, the Git fixture failed five checks, including the actual pre-push rejection for two accepted tasks.
- 14:53 Bound CI receipts to resolved base and HEAD, comparison operator and live task paths and IDs. Recheck after build and at acceptance. Local single-task verification remains separate.
- 14:53 Framework selfcheck and all 92 conformance tests passed, including ten Git integration checks. Product Ruff passed. Framework lint retains a pre-existing unused local variable in verify_plan; no new syntax or undefined name errors.
- 14:53 Local build and smoke exited 0, 726 tests passed and one skipped. Scanned 157 tracked files and both 156-file source exports. Full remote checks remain required.
