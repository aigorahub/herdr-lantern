## Set up the Lantern monitor

When this chat first has unfinished recurring work, use one Kata job for all
of it, including later assignments. Use the project and Lantern target below.
Check that hc get on HC_TERMINAL_ID shows a live, reporting Lantern home with
no herdr-kata.agent label. Check kata cron capabilities for a single local,
unpaused project (execution mode all, replica false). If any check fails,
report the block. Never use a second scheduler.

Field Status must be open. Wakes require the original helper to be in
the foreground and report `idle` to Herdr between turns. Lantern
installs a Stop hook for Claude Code on macOS and Linux. Native Windows
Claude and other helpers need
their own integration to report `idle`. If SCHEDULES shows `done` or no
status at a due check, explain this requirement to the user.

Use installed Kata help and specify the project on every project call. List the
project’s jobs first. If herdr-kata claims this target, stop and report the
conflict. Never change a herdr-kata job. Reuse only the every-minute monitor with
adapter "lantern" and executor equal to this target. Leave user schedules alone. If several match or
the definition differs, stop and tell the user. If none exists, show the
ULID from kata cron new-uid in this turn before creating the job. After an
uncertain create, show that UID and list matching jobs before retrying with
the same UID. Verify with kata cron job show.

Use an enabled version 1 job named Lantern monitor with cron `* * * * *`,
timezone UTC, overlap forbid, catchup skip, issue kind per-run with title
"Lantern monitor", and action kind execute with prompt "Check outstanding
work". Set the two options above. Never include task details or local IDs.
