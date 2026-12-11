# Lantern must preserve work and report the correct state after a failure.

## Mission

Keep one owner for each change to a pane, result, saved reset, message or cached reading. Make recovery use current evidence. Preserve earlier work when an operation has an unknown result.

## Scope

Use herdr-lantern at a90e3eee532ddb0edbacc3a5ac3ff8a8eb0ffad9 as the audit baseline. All line numbers refer to this commit unless a PR head is given. The plan covers F1 to F11 and the three open GitHub items. It excludes new scheduler features, deployments and releases.

## Handoff for all batches

Run lantern-audit-a90e3eee uses fix/lantern-audit-a90e3eee. One host owns all changes. Use plans/lantern-audit.md, learnings.md and .elves/runtime/audit/{survival-guide,execution-log,worker-packet}.md. No external worker session exists. Staging grants no execution or publication authority.

After launch, take the batches in order. Read each cited guard and its callers at the current exact head. Keep the audit SHA in evidence. Limit edits to the listed surfaces, their contract docs and related tests. Leave live credentials, private state, unrelated paths, other checkouts and contributor branches alone. Use isolated fixtures. No real debit, history deletion, provider traffic or live pane changes. Keep Windows Git Bash and Python 3.9 support. A simulated response proves only the local contract.

For each row report ID, full SHA, observed result, test or source location, residual uncertainty and review verdicts. For each changed behavior show the smallest relevant failure on the prior revision and success on the fixed revision in exact copies. Do not weaken an existing test. Keep two independent reviewers outside the contributor set. Each writes a separate verdict with the exact head. Recheck each premise. Return a fix to its reviewer, or to both if shared or broader. Stop on disagreement. Update execution log, session and guide after each batch. Report completed batches against ten.

## Batches

### Batch 1 [B1]: Preserve pins and incomplete work.

High risk. F1 and F6. Build on bin/field_status.py:132-158,260-312,459-503,570-609,635-657,741-782,834-860 and bin/desktop.py:805-807,966-971. Review the full lock interval. Atomic file replacement alone loses independent writes. Include bin/goals-floor:38-69,215-219 and launch.sh:678-695. Extend tests/field_status.py and tests/smoke.sh. No dependency.

**Acceptance criteria:**
- [ ] B1-A1: A concurrent Keep update and a monitor note both survive. Cleanup respects the pin at its final check. Removal still works.
- [ ] B1-A2: Only the actual home has the home exemption. A stopped assignment with the same display name remains pending after a rename.
- [ ] B1-A3: A malformed inventory preserves the prior row, epoch and action token. A failed or incomplete scan cannot report an empty floor or a successful pending check. A valid empty scan can.

### Batch 2 [B2]: Separate quota recovery from permission to resume.

High risk. F2. Use bin/codex_resets.py:265-302,332-368,395-425,452-545,550-618 and manager-duty.md:98-114. Review account, seat, grant, boundary and model pool together. Preserve the durable key, cap and uncertainty rules. Extend the fake server in tests/plan_usage.py. Depends on B1 for the current representation of work.

**Acceptance criteria:**
- [ ] B2-A1: Both direct and lost replies can record recovery but cannot resume a changed session, turn, assignment or active seat. A matching idle assignment can resume.
- [ ] B2-A2: A blocked model pool overrides global permission, an improved low window and nothingToReset. A clear pool still permits valid recovery.
- [ ] B2-A3: Restart uses the original key within the retry limit. Uncertain results block new spending. The log states how to handle unresolved evidence without deleting the ledger or guessing a debit.

### Batch 3 [B3]: Give each headless result one writer.

High risk. F3. Review bin/codex_headless.py:47-62,138-206. Keep the reservation through publication. Protect partial results and preserve distinct jobs. Use tests/codex_jobs.py with a fake runner. Independent of B2.

**Acceptance criteria:**
- [ ] B3-A1: Simultaneous use of one job name starts one writer. Neither final nor partial output can replace a prior result. An interrupted reservation has a safe recovery path.
- [ ] B3-A2: Check the resolved output directory against the checkout root before creation or permission changes. Cover a nested working directory and a redirected result path. An external result directory still works.

### Batch 4 [B4]: Bind reopening and shutdown to one home.

High risk. F4 and F5. Review open.sh:59-77,115-136, lib.sh:946-981, launch.sh:173-177, evening.sh:75-145 and bin/lantern_session.py:41-100,174-199. Distinguish absence from a failed lookup. Use tests/day-boundary.sh, tests/session_cleanup.py and tests/smoke.sh. Depends on B1.

**Acceptance criteria:**
- [ ] B4-A1: A transient lookup failure followed by a live match focuses that same pane once. A confirmed dead home still permits replacement.
- [ ] B4-A2: Require positive evidence of pane absence on the correct server and exact process exit. Keep history on errors. Compare the original session ID before deletion. A changed receipt cannot redirect cleanup.
- [ ] B4-A3: A valid handoff and an unchanged exited helper permit exact cleanup. A failed handoff preserves the home.

### Batch 5 [B5]: Resolve only launchable models.

Standard risk. F10. Review bin/model-route.py:98-132,218-242,277-284,359-449, bin/model-preflight.py:386-432, bin/model_catalog.py:263-270 and bin/onboard:162-206. Preserve explicit IDs. Use tests/models.py, tests/gemini_models.py and tests/smoke.sh. Independent of B4.

**Acceptance criteria:**
- [ ] B5-A1: Deep Fugu requires the regular tier. Routing and preflight exclude retired models consistently. Empty effort inventory returns a useful refusal.
- [ ] B5-A2: An explicit Grok fast ID wins when both forms exist. Cursor fast aliases report the effort and speed of the selected ID.
- [ ] B5-A3: Gemini inventory remains available but cannot become a launch default. Two state roots that share a config cannot corrupt it. An interrupted apply permits safe recovery without taking a live lock.

### Batch 6 [B6]: Report switch delivery from the exact pane.

Standard risk. F7. Review bin/agent_switch.py:45-76,137-189, bin/herdr:24-26, lib.sh:693-766, launch.sh:374-383,453-469 and prompt.md:691-697. Use tests/agent_switch.py and tests/smoke.sh together. Depends on B5.

**Acceptance criteria:**
- [ ] B6-A1: Recheck source identity and work location using supported fields. Record any legacy identity limit. Read the created pane and send its required brief once before the task.
- [ ] B6-A2: A failed post-read cannot confirm delivery. Multiple valid wrapper outputs cannot invalidate a successful action. Preserve a consumed offer and identify the tab to inspect after an uncertain send.

### Batch 7 [B7]: Preserve message outcomes across retirement.

Standard risk. F9. Review bin/team_mailbox.py:144-220,240-338 against plans/team-protocol-v1.md:64-91. Extend tests/teams.py. Retain sender authentication, digest checks and the original sequence. Independent of B6.

**Acceptance criteria:**
- [ ] B7-A1: Retirement expires an overdue queued message first. The expired item frees its slot. Unexpired unresolved work stays visible.
- [ ] B7-A2: After a lost acknowledgement and receiver retirement the authenticated sender gets the recorded result for an identical retry. Reject changed content and new delivery to a retired member.

### Batch 8 [B8]: Reconcile native readings and Windows support.

Standard risk. F8 and PR #125 at 8ceef4f616d835a9d099d70c37918572e17ef953. Review bin/plan_usage.py:225-255,302-342,375-429,461-491,645-714 and bin/usage_sources.py:406-411 with bin/usage_runtime.py. Use tests/plan_usage.py. Depends on B2 and B5. Check the current PR head and main before integration. Reuse accepted work once. Keep its history and record the range. No direct writes to the contributor branch.

**Acceptance criteria:**
- [ ] B8-A1: Reconcile the Windows path and source changes against the current branch. Preserve native rows, Unix discovery and the Windows fixtures. Separate fixture proof from real account evidence.
- [ ] B8-A2: A changed configured account without tabs plus a failed second scan cannot publish a previous account value. An unchanged account retains valid cache use.
- [ ] B8-A3: Resolve local profile identity before exclusions. Excluding Codex retains Fugu without a Codex request. A failed second login remains visible when another login supplies the limiting value.

### Batch 9 [B9]: Reconcile the TeamClaude contribution.

Standard risk. PR #120 at 977a0477b6044deddc5396c90cad5f3551b50463 conflicts with main. Depends on B8. Compare that head at bin/plan_usage.py:235-259,339-388, bin/usage_sources.py:203-235,548-557, tests/plan_usage.py:787-806,1109-1126 and README.md:377-403. Review shared usage runtime, docs and changelog. Recheck the current head. Use only distinct changes. Keep the separate pool design from the code. The PR summary describes replacement.

**Acceptance criteria:**
- [ ] B9-A1: Identify the cause of both macOS failures from run 46593396446. Modern and legacy TOML overrides and configured Fugu produce the intended loading state. Preserve the original assertions.
- [ ] B9-A2: Show separate TeamClaude pool and Codex readings alongside native rows when configured. Keep native reset balances, Windows behavior and the unconfigured path. Record the exact disposition of each PR without duplicating merged work.

### Batch 10 [B10]: Match the public contract to the result.

Low risk. F11 and issue #121. Depends on B1 through B9. Review README.md:31,215-227,301-339,406-412,755, helper.conf.example, lib.sh:15-72, docs/index.html:344-348, howto.html:297-301 and bin/terminal_readout.py:48-65. Use tests/plan_usage.py and the existing configuration smoke checks.

**Acceptance criteria:**
- [ ] B10-A1: Published examples parse as shown. Explain Claude and Grok sources, OS support, reset authority and the switch and recovery rules consistently.
- [ ] B10-A2: A one-row pane shows a data row when one exists. Larger panes retain the footer where it fits.
- [ ] B10-A3: Record the disposition of #121 against kata-monitor.md. Keep Kata as schedule owner and its existing missed-run policy. Keep the field watcher observational. Do not introduce a second clock or claim delivery from a recorded run.

## Master Acceptance

- [ ] M-A1: Account for F1 through F11, #120, #125 and #121 with exact revisions, before and after evidence, decisions and remaining external limits.
- [ ] M-A2: Each batch and the cumulative head have two independent acceptable reviews at the exact revision. Resolve findings with the required delta reviews. Reconcile all review comments.
- [ ] M-A3: Show the newest full tests workflow for the final reviewed PR head across Linux, macOS, Windows and Python 3.9. Distinguish any earlier failures from results on this head.
- [ ] M-A4: Validate the committed acceptance record, keep the operational files private outside authorized evidence handling and show the final product diff. Stop at a reviewed PR unless landing is authorized separately.
