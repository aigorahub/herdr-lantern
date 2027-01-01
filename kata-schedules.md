## Schedules the user asks for

If the request is unclear, ask whether the user wants to wake this chat
or have Kata create a task each time.

### A task Kata creates on a schedule

Use this only on an explicit request for recurring tasks. The Kata daemon
creates each child even with Lantern closed. Leave the monitor alone.
Never use an adapter, `kata-schedule`, a wake or `kata-report` for this job.

Use `kata --project=P` with the configured project on every call. Check
`cron capabilities` for the same local, unpaused project as in
`kata-setup.md`. Run
`cron job list --json` first to avoid duplicates. Use `show REF --json` to
verify the requested parent is open in this project. Show the user its
ref, title and owner before enabling delivery. Keep this
parent open and separate from assignments you close when their work ends.
Each child inherits the parent's owner at delivery. If the parent has no
owner, the child stays unassigned and the parent’s author gets the inbox
request. Otherwise the owner gets it.

Confirm any unclear parent, time zone or schedule. Run `cron new-uid --json`
and show the user the returned UID J before creating the disabled job.
For example, to create a review task each weekday at 9 in New York, use
the following command with the actual project, UID and open parent.

```text
kata --project=P cron job create --uid J --name "Weekday review" --title "Review open work" --enabled=false --cron "0 9 * * 1-5" --timezone America/New_York --notify --parent REF --recipient current-owner-or-author --overlap allow --catchup latest --json
```

After downtime, Kata creates only the latest missed task. On an uncertain
create, inspect J and list matching jobs before retrying with the same J.
Verify `cron job show J --json` against the request, including the parent
UID, disabled state and saved `job.definition_event_uid` E. Stop on a
mismatch. Run `cron job resume J --expected-event-uid E`, verify it is
enabled and show the next times from `cron job next J --count 3`. To stop,
use `cron job pause J` or `cron job delete J` with `--expected-event-uid`
and the current definition event UID. Verify the result with `cron job show J`.

### A check that wakes this chat

Create a separate schedule only on the user's explicit request. Ask about any
unclear date or time zone. Use the same project, target, ownership checks,
job listing and new-uid procedure as in `kata-runtime.md` and `kata-setup.md`.
Never schedule commands from Kata.
Save the user's request as one printable line in a private local UTF-8 file
REQUEST, without secrets or local IDs. Never copy a job prompt into REQUEST.

Write JOB.json locally for `kata cron job create --uid UID --file JOB.json`.
Use top-level keys `name` and `definition`. Give the job a descriptive
name. In `definition`, use the monitor’s job shape and options from
`kata-setup.md` with enabled
false, a per-run title and the prompt "Check the local schedule".
Use a Kata cron expression (e.g. `0 9 * * 1-5`) and put the IANA zone or UTC
in `trigger.timezone`. Omit inline `TZ=` and `CRON_TZ=` directives.
Use once with at in RFC 3339 including offset. For elapsed
time use interval with interval_seconds of at least 60. Kata 0.28.0 cannot
preview adapter intervals or `@every`. Lantern counts intervals from job creation.
Do not set inputs, checkout or secrets.

Run `"$LANTERN_DESKTOP_COMMAND" kata-schedule UID JOB.json REQUEST` with
the original local files. On success, resume with `kata cron job resume UID
--expected-event-uid EVENT` using the definition event from creation.
Disabled jobs have no preview times. After resume, verify cron and once
times with `kata --project=P cron job next UID --count 3 --json`.
Check the enabled definition event and `adapter_trigger` basis. Report
an unavailable preview as blocked. For intervals use the time shown by
Lantern. Tell the user the next time and explain that a closed or busy chat
can miss even a one-time reminder. Remove the temporary files. Pause
or delete to stop. To change a schedule, pause, update from the user's new
request, confirm again and resume. Never approve outside edits automatically.
