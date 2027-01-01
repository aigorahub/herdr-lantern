# Changelog

All notable changes to Lantern, by Elves are documented here.

## [Unreleased]

### Added

- `lantern-app kata pr-open REF URL` records an open GitHub PR on an assignment
  this chat registered and claimed. In Kata it saves the link, "PR open,
  awaiting merge" as what remains and the `needs-review` label. In Field Status
  it marks a finished agent's unreviewed turn as not complete. If the agent is
  still working, run it again once the agent stops. Agents stopped as blocked
  or in error are left for the chat to review. Running it again does only what
  is left. `--replace` changes an existing link (#225).

## [0.24.0] - 2026-12-30

### Added

- `lantern-app kata recover` lists open assignments after a restart with their
  claims, what remains, pull requests and the next step for each. It only
  reads. Automatic pickup waits for kenn-io/kata#2638.
- On macOS, with the optional `vibepulse_export` setting in
  `usage-preferences.json` set to the path of VibePulse's `vibepulse-export`
  helper, Plan Usage shows VibePulse's estimated spending beside subscription
  limits (#210).
- Monitors, cron schedules and one-time reminders use the times reported by
  Kata, supporting a wider range of cron schedules. These wakes require Kata
  0.28.0 or later (#203).
- The reap preview says whether each finished helper's checkout has
  uncommitted changes or could not be checked (#213).

### Changed

- Codex Astra coordinators use persistent mode when the installed catalog
  advertises it and no explicit effort is configured. Worker and reviewer
  defaults remain unchanged, and `astra persistent` is now a valid route.

- In Kata record mode, every assignment needs a live timed claim before an
  agent starts. Field Status refuses to register an unclaimed issue or a local
  work key. The chat is told to renew its claims during monitor passes and
  to stop work when one is lost. Nothing renews them in the background.
- PROJECT shows what remains for ready, blocked and parent issues. Work marked
  stuck counts as blocked instead of needing you.
- `lantern-app open` no longer sets up **Copy terminal ID** or changes your
  desktop layout, tab bar or menus. Run `lantern-app tab-copy enable` to add
  it. Existing copies stay active, but `open` no longer upgrades older ones. If
  `lantern-app tab-copy status` shows `"needs_update": true`, run
  `lantern-app tab-copy enable` to update. `lantern-app tab-copy revert`
  restores the original layout. `lantern-app tab-copy` with no action now shows
  the status instead of enabling the copy (#129).
- PROJECT reads the highest-priority Kata issues first, with a fallback for
  older Kata versions, and keeps older issues that need attention visible
  (#201).
- Codex agents launched by the legacy plugin can load the full Lantern
  instructions instead of stopping at Codex's default 32 KiB limit (#147).

### Fixed

- `agent-switch start` waits for the replacement's first turn to start, so
  a long first turn no longer reports a failure. If confirmation times out,
  the offer stays used and the error asks you to inspect the pane (#181).
- After a failed agent prompt, Lantern presses Enter only if the message
  appears on a new prompt line. Matching old text no longer submits an
  unrelated draft (#191).
- The evening command accepts handoffs with Windows line endings (#188),
  checks for Python before the audit (#186) and recognizes Claude when its
  process name is a version number (#180).
- When Python's time zone data is missing on Windows, Plan Usage now says
  Claude's reset time needs the `tzdata` Python package (#128).
- `codex-headless` sends the prompt to Codex as UTF-8 and reads it from
  standard input as UTF-8. Under a Windows code page, a character such as `→`
  crashed the run and blocked its job name, and `é` arrived as a wrong byte
  (#164).
- Claude weekly reset times without a year use the year closest to the
  current time, so an expired December 31 reset read on January 1 is shown as
  expired (#166, #209).
- Claude preflight recognizes more weekly usage lines, including Windows line
  endings and day counts, and Plan Usage shows monthly limits (#209).
- An invalid `usage-preferences.json` now pauses usage requests and shows a
  warning. Codex saved resets keep their per-run limit and unfinished
  attempts when a team's seats change, and start a new run once every
  registered terminal has closed (#209).
- Relayed agent prompts keep an explicit timeout instead of adding the default
  timeout after it (#195).
- Field Status keeps migrated review notes and matching reviews across
  upgrades, wraps notes to the terminal width, and can close a verified
  npm-launched Codex process. Goals and Elves run lists show current results
  more accurately (#206).
- After Lantern is moved, opening the desktop chat with Claude replaces its
  stale Claude status hooks. Editing settings preserves symlinks and handles
  files that start with a byte order mark, and chat labels show the effective
  effort. On desktop, doctor detects `cursor-agent` and warns that Gemini needs
  the legacy plugin (#208).

## [0.23.0] - 2026-12-16

### Added

- Set `HELPER_DECISIONS_FOR="Name"` to turn the Field Status pane into the
  date and time plus a numbered "Decisions for Name" list. Lantern keeps the
  list with `field_status.py decision set|clear`. The full view stays the
  default.

## [0.22.0] - 2026-12-15

### Added

- Desktop Lantern can use a local Kata project to track assignments (#121).
  Run `lantern-app kata on --project acme` to opt in. Check settings with
  `lantern-app kata status`, diagnose problems with `lantern-app kata doctor [REF]`
  and turn tracking off with `lantern-app kata off`. The legacy Herdr plugin
  keeps its existing workflow.
- Field Status shows open and ready issues, parent progress and work that
  needs attention. Add `--inbox ADDRESS` to show requests under NEEDS YOU
  without clearing them. Ask Lantern to take an existing issue or group
  new assignments under a parent.
- Ask Lantern to wake the idle chat for unfinished work or a locally
  confirmed reminder. Field Status records each run before sending a wake.
  For recurring tasks that should continue while Lantern is closed, ask
  Lantern to schedule child issues under an open parent in Kata.
- SCHEDULES shows enabled jobs, pauses, recent runs and available delivery
  details, including in the existing herdr-kata monitor mode.
- Right-click a Herdr Desktop tab to copy its terminal ID. On macOS,
  Command-click copies it without switching tabs.

Thanks to @salmonumbrella for the Kata work in #130, #131, #132, #133,
#135, #136, #137, #138, #139 and #140.

### Fixed

- Lantern recognizes supported personal Copy terminal ID menus and upgrades
  older menus so a disappearing copy row cannot change which action runs.
  Each managed copy keeps its original layout for rollback. Desktop skips
  mod panes without terminals and preserves Unicode paths in herdr-app,
  hc and bridged snapshot replies on Windows. Thanks to @nicksainato for
  the Desktop fixes from #134 integrated through #142.
- Desktop chat and Field Status share the same settings and state even when
  `LANTERN_CONFIG_DIR` or `LANTERN_DESKTOP_STATE_DIR` is relative.
  Lantern accepts Windows line endings
  and preserves ANSI settings alongside new UTF-8 values. Windows helpers
  read long prompts from the workdir when the launch command would be too long.
- Record mode verifies the local daemon, project and issue identities.
  Complete requires matching evidence from a new done close. Two panes
  cannot reuse one close. Unconfigured chats keep local reviews.
- The chat checks that its Kata identity matches the inbox address before
  replying to a request or clearing it without a reply.
- Before delivery Lantern rechecks the configuration, schedule, running
  observation and foreground helper. Windows looks up native Kata tools
  on PATH. Field Status discards stale inbox requests, marks partial
  counts and reads the latest runs together when Kata provides them.

## [0.21.0] - 2026-12-12

### Added

- Plan Usage measures Codex and Claude tabs on Windows. Lantern reads a
  64-bit agent's program path and environment when it runs as the same
  user, and finds its home the way the agent does: Codex from the Windows
  profile folder, Claude from `USERPROFILE`. A pinned Claude row also accepts
  npm's `claude.cmd`, except from a folder whose path has `&`, `^`, `%`, or
  `!`, where npm's own launcher can't run. Before, every such tab showed
  "Account unknown". Claude reads its own `/usage`, so it no longer waits on
  CodexBar there; Grok still does. Claude's reset time on Windows needs
  Python's `tzdata` package; without it the reset stays unknown.
- Configuring TeamClaude adds `TC Codex` beside the existing `TC pool` and
  native rows in Plan Usage. The Codex pool averages enabled Codex subscription
  accounts with a reading for that window.
- Codex seats whose effective provider points to the configured TeamClaude
  Codex route count toward `TC Codex` when their config predates the running
  process. Both `-c` and inline or separate `--config` overrides are supported.
  Seats that reopen saved threads keep their usual OpenAI readings or notices.

### Changed

- Team leads merge a pull request once its reviewers and required checks are
  green. `manager-duty.md`, the desktop and legacy team briefs, and the README
  no longer list merge with the actions that need authority from the current
  request. Deployment, publication and financial actions still do. Elves runs
  keep the Elves merge rule, and the Lantern helper still never merges.
- The existing Claude `TC pool` row weights enabled subscription accounts
  with a known tier and a reading for that window, using TeamClaude's tier weights.

### Fixed

- Field Status preserves pins and pending work across incomplete scans.
  A single row pane shows data when there is no room for a footer.
- Reopening and cleanup check the original home and server. Headless jobs
  reserve their result names. Mailbox retries preserve completed deliveries.
- Reset recovery checks the current assignment and model pool. Provider
  switches keep a record of uncertain delivery. Model checks now reject
  unavailable routes before launch.
- Plan Usage checks the current login before it reuses cached readings.
  A failed login remains visible when another login sets the lowest limit.
- `bin/model-preflight claude` accepts the `Estimated cost:` first line that
  Claude Code 2.1.339 and later print for `/usage`. Before, every Claude model
  failed with "unrecognized usage text". The older `Total cost:` form still
  works, and error output still fails the check.
- Plan Usage reads Claude's week again. Claude Code 2.1.345 prints
  `Current week (all models): 68% used · day 1 of 7 · resets …`, and the
  added `· day 1 of 7` stopped the line from matching, so every Claude read
  came back with no limits. That note is now allowed right after the
  percentage; every other form reads as before.
- TeamClaude quota requests use a validated host and port. The pool footer
  reports configuration errors, failed refreshes, and access denial. Pool readings remain valid
  as tabs join or leave, and mark a window stale when its earliest known
  included reset is due.

## [0.20.0] - 2026-11-28

### Added

- Windows desktop support (experimental): `bin\lantern-app.cmd` and
  `bin\lantern-app-read.cmd`, a `.cmd` launcher from `install`, Python
  launches instead of `sh`, a chat and readouts that wait on their child
  process, and Windows quoting for Claude hook commands.
- `bin/onboard` works in a desktop session. It uses the desktop config and
  state paths and checks for `hc` and `herdr-app`.

### Fixed

- An agent behind Herdr's shell wrapper, including the login form `-lic`,
  reports its own PID, so Plan Usage can bind its account. Without one
  verified child, Lantern keeps the shell and still reports Account unknown.
  An old readout launched through a login shell is now replaced on upgrade.
- A Complete outcome stays Complete when a legacy or bridged pane turns from
  done to idle after you view it.
- Desktop panes for Cursor (`agent`, `cursor-agent`) and omp (`oh-my-pi`)
  are recognized, and Field Status reap matches omp panes.
- Chat reads and writes its instruction files as UTF-8.
- The desktop docs agree on platform support, describe desktop `onboard`
  and count parked sub-agents in Plan Usage. `lantern-app` usage names
  every command.

## [0.19.8] - 2026-11-27

### Changed

- A saved team now grants its lead one Codex usage reset per run by default.
  Set `usage_resets.max_per_run` to 0 to turn resets off.
- `switch_below` now defaults to 1, so a seat switches or resets only when
  less than 1% of its usage is left.
- Memory & Disk uses the workspace and tab as the agent label when available.
  Use Left and Right Arrow to scroll through long names.

## [0.19.7] - 2026-11-27

### Added

- A saved team can grant its Lantern lead a capped number of Codex usage
  resets per run. Lantern checks the live seat and active quota pool,
  waits for a near refill, and records each attempt before the request.

## [0.19.6] - 2026-11-27

### Changed

- Memory & Disk identifies agent tabs and shows package, script, and folder
  context for runtime processes when available. It reports swap use and
  shows changes in resident memory over up to an hour.

## [0.19.5] - 2026-11-27

### Added

- The desktop app has a Memory & Disk pane. It shows memory pressure,
  the five largest memory consumers, and free space on the system disk and
  on Aigora Work when mounted. The right column gives equal space to Field
  Status, Memory & Disk, and Plan Usage.

## [0.19.4] - 2026-11-26

### Changed

- Lantern includes native `hc` peer communication instructions in each
  new desktop agent's launch task or setup brief.

## [0.19.3] - 2026-11-22

### Added

- Cross-provider fallbacks. A team seat can list ordered `fallbacks` (exact
  harness, model and effort). When the seat's provider has less than
  `switch_below` percent (default 10) of its weekly or 5-hour window left,
  or the seat stops at a usage limit, the manager moves the work at a clean
  boundary to the first fallback in a different usage pool with known usage
  above the threshold. Unknown usage never triggers a switch. The fallback
  gets the roster and a compact handoff. It never reviews its own change and
  never raises permissions. A lead switch is announced to the user first.
  Seats without `fallbacks` keep the old rule: report and wait.
- Saved yolo. A team seat can set `"permissions": "yolo"`. Lantern maps it
  to the harness flag (Codex `--dangerously-bypass-approvals-and-sandbox`,
  Agy and Claude `--dangerously-skip-permissions`, Grok `--always-approve`)
  and does not ask again. A fallback inherits the setting of the seat it
  replaces. Authority for merge, deployment, publication and financial
  actions still comes from the current request.

## [0.19.2] - 2026-11-22

### Added

- Plan Usage reads the Google (Antigravity) quota from the current macOS
  login Keychain when the legacy token file is absent. It stores only a
  digest of the login and drops the row when that login changes. It counts
  only the Gemini Models group and skips disabled buckets.
- `usage-preferences.json` in the shared Lantern state can hide services
  (`excluded_providers`) and keep Claude, Google, or Grok visible with no
  open agent (`pinned_providers`).
- Plan Usage reads Claude limits directly with `claude /usage` and no model
  turn. The table keeps the all-models session and weekly limits. Model-only
  weekly quotas show as separate lines.

## [0.19.1] - 2026-11-22

### Changed

- The manager keeps every agent moving. Lantern and each team lead it sets up
  watch their seats, answer questions they can resolve, recover stalled seats,
  give idle seats their next assigned action, and grant routine permission
  prompts inside the seat scope without asking the user. Scope is the
  accepted Elves run, the task and role assigned to the seat, or, at startup,
  starting the seat in its configured state in the workspace Lantern opened.
  The 0.19.0 rule that stopped and reported every startup permission prompt is
  replaced. `startup: "ask"` still reports startup blockers without keys.
- The rules are in the shipped `manager-duty.md`. The desktop and legacy
  paths both include it and give it to each team lead. User guidance, team
  files and workflow principles cannot override it.
- Still escalated to the user: login, account or credential choice, plan,
  quota or payment, actions outside scope, unauthorized merge, deployment,
  publication or financial actions, permission-mode increases, permanent
  broad access, host dialogs and unknown screens.

## [0.19.0] - 2026-11-22

### Added

- Managerial guidance. Lantern ships a default `guidance.md` and gives it to
  every team lead it sets up, on the legacy and desktop paths. The defaults
  are: divide the work so it is done correctly as fast as the resources
  allow, give agents verifiable goals and do not micromanage, give image
  models the reference instead of a description, and send multimodal work to
  the strongest multimodal seat. An optional `guidance.md` in the config
  directory adjusts the management defaults. It cannot change safety,
  permission or authority rules.
- Saved teams in `teams/<name>.json` in the config directory. A team maps each
  role to a harness, model, effort and optional service tier. Lantern checks
  each seat with `model-route` and `model-preflight`, or the installed CLI
  catalog, and reports an unavailable model instead of substituting. A named
  team takes priority over saved Elves routes. Repository vetoes and safety
  rules still outrank it. Opening a team is setup only.
- Saved workflows in `workflows/<name>.md`. "Set up the <name> workflow" opens
  the named or default team, gives the lead the guidance and the workflow
  principles, and waits for a task. A workflow name is never an invoke phrase
  and grants no authority.
- Lantern saves guidance, teams and workflows by chat ("save this as my X
  team"). It writes only those files in the config directory, under a lock,
  with symbolic link checks and an atomic rename.
- `field_status.py reap` lists finished agents that can be closed. With
  `--yes` (or `--pane <id> --yes` for one helper) it closes only agents that
  are done with a recorded Complete outcome. It never closes Lantern's home
  pane, a kept pane, anything working, blocked, idle or in error, or a desktop
  agent that still has a running child. The desktop prompt offers to close a
  verified helper only with the user's yes, and checks machine load before
  starting new agents (#94).
- Optional Kata-backed same-chat monitoring for desktop Lantern packs.
- Field Status shows a busy-machine line under its heading when the 1-minute
  load is above `LANTERN_LOAD_WARN` times the CPU count (default 2; skipped
  where load isn't available, such as Windows) or when at least
  `LANTERN_DONE_WARN` finished agents are still open (default 20). Setting
  either to 0 turns that check off. The line is shortened to fit the pane
  width, only informs, and closes nothing.
- `LANTERN_LAUNCH_GUARD=warn` makes `herdr agent start` through Lantern's wrapper
  warn once on stderr when the one-minute load exceeds `LANTERN_LOAD_WARN`
  times the CPU count. It gives up after a few seconds and preserves the
  launch's output and exit code. The guard is off by default and has no effect
  on Windows. It checks local load and leaves the done count to Field Status.

### Changed

- One general startup rule replaces the per-harness Codex and Claude startup
  gates. The lead clears only startup screens (workspace trust, first-run
  confirms, welcome and release notes) on a seat it opened, with the least
  privilege, on every harness and on both launch paths. It stops and reports a
  login, account, quota or payment screen, any tool or command permission,
  and any unknown screen. A seat counts as ready only when a fresh pane read
  shows the usable input prompt. A team can set `startup: "ask"` to report
  blockers instead. Agy and Grok seats no longer stop at startup.

- On Linux and macOS, Plan Usage tracks a read's helper processes by asking the OS
  directly instead of starting `ps` several times a second (#89).
- Documentation: the README and both guides say the Herdr desktop app is
  supported on macOS and Linux only for now, that its readouts include the
  agents whose panes sit in a tab, which tools belong to the legacy plugin
  workflow, and that legacy Field Status notes, Keep pins and mailbox state
  aren't migrated. The README's Tests section lists the separate suites and
  what CI runs (issues #92 and #88).

### Fixed

- On the desktop, Plan Usage counts a sub-agent parked outside any tab, such as
  a background reviewer, under its parent's tab, so its provider row no longer
  disappears. Field Status still lists only agents in tabs (#88).
- Plan Usage keeps a tab's last verified account binding, and any usage read
  already in progress, through one Herdr read timeout. A second timeout in a
  row, or any account, process or file change, still drops it at once, and a
  read started before a drop is never applied afterward (#87).
- A Claude usage timeout, nonzero exit, unparseable result, error flag, or
  unrecognized usage text no longer blocks seating. Preflight still reads
  usage, on its own 10 second timeout, and reports `quota: unknown` with a
  short `quota_note`. The initialization catalog remains the hard gate for
  model and effort. A parsed bucket at 100% or a hit-limit line still marks
  that model unavailable and keeps the substitute list. An explicitly
  logged-out Claude account still fails. A missing Cursor CLI on a Claude
  catalog miss returns no substitute instead of exit 2.
- In the Herdr desktop app, reopening Lantern restarts Field Status and Plan
  Usage readouts still running old code, and reports custom readouts instead
  of restarting them (issues #86 and #92).

## [0.18.1] - 2026-11-10

### Fixed

- In the Herdr desktop app, Plan Usage no longer stops at "Herdr server
  status timed out". Both readouts read the app and `hc` in their own
  process instead of starting the read-model command for every list and
  process check: Field Status reads once per check, and Plan Usage reads
  twice, confirming every agent's process on a fresh read. The read finds
  `hc` and `herdr-app` in the usual user folders when PATH lacks them.
- When Herdr is slow or unavailable after a verified scan, Plan Usage keeps
  its last table, marked out of date, instead of a one-line error. Values
  it never verified stay hidden, and an account whose login changed during
  a failed scan stays hidden.
- Services waiting for fresh limits share one note.
- A desktop agent that stopped with an error is listed in Verification
  Pending, can switch providers, and can't be marked complete.
- A desktop pane whose program ended no longer makes both readouts fail.
- The desktop chat follows the legacy rules for closing completed sessions,
  creates GitHub repositories as private, and rebuilds closed readouts with
  `lantern-app open`.
- Restarting Plan Usage after an update waits for an in-flight read to finish.
  A read blocked in name lookup or a socket call returns when the watcher
  stops, and a Fugu read also returns within its timeout, so the old watcher
  is replaced instead of staying stopped until the next setup. A watcher
  already running the previous release cannot abort that read, so the first
  restart can still leave the pane stopped.
- An automatic CodexBar install follows the usage read's deadline for the
  whole download, including name lookup, the connection, slow headers, and a
  stalled or trickling body. A second read waiting on the install does not
  stay blocked past its own deadline or a stop.
- Add Claude status hooks to native desktop chat launches. Herdr can show
  working, blocked, idle, and done states (issue #78).
- Replace the mailbox timestamp index with a recipient/status index to avoid
  a reproduced Windows SQLite index error during message status updates.
  Existing messages and receipts stay intact.

### Added

- Explicit Gemini seats with a static package inventory, dated lifecycle policy,
  model/effort validation and an optional managed native thinking bridge.
  Bare defaults and unknown or obsolete routes are refused. Preflight reports
  account access and inference as unknown rather than treating installed model
  constants as availability. Native CLI model remapping remains an explicit,
  acknowledged limitation; no Lantern substitution is performed.
  Launches use the legacy wrapper only. Native desktop Gemini launches are
  unsupported. Unreviewed native options are refused before a pane changes.

## [0.18.0] - 2026-10-29

### Added

- Native Herdr app support through `lantern-app`. It uses `hc` and
  `herdr-app` for new agents and workspaces. Field Status and Plan Usage
  include native agents and live connections to legacy Herdr.
- The native launcher keeps the existing helper configuration and spawn
  defaults. It repairs closed readouts and preserves existing sessions.
  The legacy plugin and its launch commands remain supported.

## [0.17.13] - 2026-10-29

### Fixed

- Plan Usage hides saved reset totals when one login's reset report is
  stale. It marks the total as unknown and asks for fresh limits, even
  when another login supplies the displayed allowance (issue #68).
- Readout setup honors a larger requested startup budget. Windows fixture
  tests allow for slow shell and Python startup. Timeout errors identify
  the command phase and actual limit (issue #67).
- The deleted-program test waits for its process to start before removing
  the executable. This removes a race with the macOS program loader.

## [0.17.12] - 2026-10-27

### Fixed

- Claude model routing and preflight work again on Claude Code 2.1.311 and
  other builds that exit before a piped `claude --help` finishes writing.
  Before, both stopped with "Claude help has no model choices" because the
  pipe cut off before `--model` appeared. Lantern now writes `claude --help`
  to a temporary file instead of a pipe, cleans it up right after, and retries
  when the output is still incomplete. Reported by @pacificera.
- Linux CI runs on Ubuntu 24.04 again. GitHub's `ubuntu-latest` moved to
  Ubuntu 26.04, which has no Python 3.9 for the oldest-Python job, and the
  smoke test now waits for the background update check to finish before it
  removes its launch state ([#71](https://github.com/aigorahub/herdr-lantern/pull/71)).

## [0.17.11] - 2026-10-16

### Added

- Plan Usage shows saved usage resets. When a service has any, Resets and
  Expires columns show how many and when the oldest expires, in local time.
  Codex reports its reset credits in the usage read Lantern already makes.
  Services that don't report resets show --. Narrow panes add one line under
  the table instead. Lantern never spends a reset.

## [0.17.10] - 2026-10-16

### Fixed

- Claude tabs keep their Plan Usage reading after Claude's updater deletes
  the version they run. Before, every such tab showed Account unknown until it
  restarted. Lantern uses the version that `~/.local/bin/claude` starts now,
  and only from the same `claude/versions` folder.
- Lantern's own chat tab counts for the Claude row. It runs Claude in place of
  a shell, and that process was never read.
- Plan Usage installs the pinned CodexBar CLI once by itself when a Claude or
  Grok row needs it, with the same digest check as `plan-usage install`. Notes
  now say what is missing and what to do: "CodexBar 0.74.0 not found. Ask
  Lantern to install it", that CodexBar has no Windows build, or that
  `LANTERN_CODEXBAR_BIN` is not CodexBar 0.74.0, instead of "Dependency
  unavailable".
- A Fugu profile with no API key says "Sakana API key missing" instead of
  "Sign in required".
- Model routing and seating run on Apple's Python 3.9 again. The OpenAI and
  Fugu usage rows say they need Python 3.11 there instead of showing Account
  unknown, and a false Fugu row no longer appears. The README lists
  what Lantern needs, and CI runs the test suites on Python 3.9.
- The Plan Usage watcher no longer exits when Herdr is slow to answer its
  status check, as on a machine short of memory. The pane says the Herdr
  status check timed out and recovers on the next pass. When a scan's own
  status check times out, cached limits show as waiting for fresh values.
  `refresh` exits with a short error instead of a traceback.
- A usage read whose cleanup times out now counts as a failed read and is
  retried later. Before, it also ended the watcher.

## [0.17.9] - 2026-10-13

### Fixed

- Plan Usage reads Claude tabs from the native installer. Those tabs run a
  versioned file such as `~/.local/share/claude/versions/2.1.292` and showed
  Account unknown. Lantern accepts that file only inside a `claude/versions`
  folder with a version number name. Other executable names still show
  Account unknown.
- `sh bin/plan-usage install` works with Homebrew Python, which ships without
  CA certificates. Downloads and Fugu reads use the system's certificates in
  that case, then certifi. Verification stays on, and the release digest check
  is unchanged.
- Reopening Lantern or running `pane` after an update replaces a Field Status
  or Plan Usage watcher still running the old code. Before, the old watcher
  kept running and held the usage collector.

## [0.17.8] - 2026-10-11

### Fixed

- Plan Usage keeps the configured Fugu plan visible after short review commands
  end. It shows session and weekly percentages left, plus the weekly reset.
- The reader uses the local fugu profile and its configured key from the
  environment or private .env store. It makes no model calls. Keys never enter
  the shared cache. Changed keys or profile files hide prior values.
- Standalone modern Fugu profile files work without a main Codex config file.
- The background version check replaces its file in one step. Readers no longer
  see an empty file during the write.

## [0.17.7] - 2026-10-11

### Removed

- Removed one person's settings from what every install ships. The first is
  the Daily-Tasks headless profile, `codex-headless --profile daily-tasks`,
  which had a fixed `C:\Claude\Daily-Tasks` folder and a fixed
  `5.6 luna xhigh fast` model. Use `--cwd <folder>`, and add
  `--model <phrase>` if you need a model. Put a personal default like that in
  your private `prompt.md` in the Lantern config directory. A leftover
  `--profile` now stops with a message that names `--cwd` and `--model`.
- The Field Status rule that always kept a Daily Tasks tab open is gone.
  Lantern Home is still never closed.
- Examples and tests no longer use personal workspace names. The Windows
  plan no longer contains a personal user path.

## [0.17.6] - 2026-10-11

### Fixed

- Claude model preflight accepts token logins whose usage output has costs
  without quota buckets. It reports `quota: unknown` after model and effort
  checks pass. Logged-out sessions and missing login evidence still fail.
  Failed usage commands, malformed usage, and exhausted quotas still fail.
- The unknown-quota path requires a text token source and a recognized
  successful cost view. Error responses and malformed login metadata fail.
  Missing or null account metadata does not break model-catalog callers.

## [0.17.5] - 2026-10-11

### Fixed

- Claude uses its total weekly reset when total and model limits have the same
  percentage. A lower model allowance still sets the weekly percentage and reset.
- Unreadable extra tabs no longer add warnings to a service with measured limits.
  Stale readings, failed updates, and required sign-ins still show warnings.

### Changed

- Percentage columns align to the right. Weekly reset times use normal text contrast.

## [0.17.4] - 2026-10-10

### Changed

- Plan Usage shows weekly reset times in local time beside each service.
  The reset belongs to the limit that sets the displayed weekly percentage.
- Tied weekly limits with different reset times show Varies. Missing or expired
  times show --. Panes under 39 columns keep percentages and ask for more width.
- Session and weekly allowances stay as percentages. Each service keeps one row.

## [0.17.3] - 2026-10-10

### Changed

- Field Status opens in the top two thirds of the right column. Plan Usage
  opens in the bottom third. Chat stays on the left.
- Setup moves verified readouts from the previous order into this layout.
  It keeps focus and running watchers. Later opens preserve manual pane sizes.
- Plan Usage shows only Service, Session left, and Week left. Each service has
  one row. Values are percentages. Reset times and plan codes stay hidden.
- Google reads structured quota groups from the native Antigravity usage
  command with zero model turns. Grok accepts the OAuth proxy source and
  reads the saved plan when an inherited API key is present.
- Fugu reads Sakana's quota API through the key selected by its Codex profile.
  Both modern profile files and legacy profiles work. No read sends a model prompt.

## [0.17.2] - 2026-10-10

### Changed

- Plan Usage shows session and weekly percentages beside their reset times.
  The table omits account IDs, model IDs, plan names, credits, source details,
  update age, and allowance bars. Narrow panes put reset times below percentages.
- Each period shows its lowest remaining allowance and that allowance's reset
  time. Separate logins keep separate values. Missing values have no percentage.
  Stale readings and past reset times keep a warning.

## [0.17.1] - 2026-10-10

### Changed

- Lantern opens one tab with chat on the left, Plan Usage on the top right,
  and Field Status on the bottom right. Existing verified readout watchers
  move from separate tabs into this layout without a restart.
- Both readouts fit their pane. Keyboard controls scroll long output and
  restore terminal settings on exit.
- Plan Usage shows one table row per service. It aligns allowance left and
  reset times. Low allowances and failed reads use color and text. Separate
  accounts keep separate allowances within the service row. The display
  omits agents and tab counts. Plain output and NO_COLOR remain available.

## [0.17.0] - 2026-10-10

### Added

- Plan Usage groups verified accounts with open agent tabs across workspaces.
  It shows allowance windows, reset times, source, and age. Codex, Claude,
  and Grok have measured sources on macOS and Linux. Antigravity shows
  Account unknown. Grok also shows Account unknown when its process has an
  API key, OAuth token, or base URL override, including an inherited value.
  These rows show tab counts without usage percentages. Windows shows
  Account unknown for Codex and Dependency unavailable for Claude and Grok.
- A private installer checks the pinned CodexBar CLI 0.74.0 release digest.

### Changed

- Lantern opens chat, Field Status, and Plan Usage in separate tabs at startup.
  Each tab has one pane. Reopening the chat restores missing readouts.
  Readouts share safe tab setup and keep focus on the chat.

## [0.16.1] - 2026-10-06

### Changed

- Green is two answers on the exact head: the PR can merge (required checks
  passed or were skipped, `MERGEABLE`, not `BLOCKED` or `BEHIND`), and it
  was tested (a `Local tests passed on <head SHA>` record from a repo
  member listing every gate as passed, passed full-suite jobs on a
  Dependabot PR, or passed release checks).
  Socket, Vercel, and skipped checks never prove that tests ran.
- Post-merge steps follow the landing path. A merge into `main` keeps the
  tag/release, deploy check, and main pull. A merge into `dev` checks the
  staging deploy and pulls `dev`. A release or hotfix into `main` gets a
  same-day back-merge PR into `dev`. Publishing the GitHub version after an
  everyday merge stays part of the kickoff's merge authority where `main`
  is the default branch; a release into `main` while `dev` is the default
  needs explicit release authority. The close bar reads the merged branch
  from the PR base.
- Session cleanup blocks on a missing required check, not on a repository
  with no checks. `gh pr checks` reporting no checks is not a failure.
- Bot reviews that ran inside PR CI (Gemini auto-comments, Claude review
  workflows) are no longer expected once a repo stops PR tests.

## [0.16.0] - 2026-09-25

### Added

- Added a durable Field Status side pane with ET time, live Herdr rows,
  explicit user actions separated from review gates, colored agent states,
  and 15-minute retention for closed Done agents.
- Added a bounded `codex-headless` route for explicitly temporary one-shot
  updates and disposable research. It enforces `codex exec --ephemeral`, live
  model preflight, safe read/write modes, private result capture outside the
  product checkout, and no credential copying.
- Added completed-session cleanup gates: durable committed/saved results,
  passed task and dependency checks, no live dependents, an identity recheck,
  and an unconditional exclusion for the Lantern home workspace.
- Added `hsh evening`/`hsh nightly` and `hsh morning`, including a Windows
  `hsh.cmd`. Evening verifies a compact private handoff before exiting Lantern
  home and never stops the Herdr server; morning creates a fresh Lantern and
  loads that handoff.
- Codex Lantern light-up now records only its exact session, pane, and workspace
  IDs in private plugin state. Evening proves the exact Codex PID has exited
  before using supported `codex delete <UUID> --force`, removing the old chat
  and child-agent records from normal history. Any identity/exit/delete failure
  retains the saved session and is reported as incomplete cleanup.
- Added a Daily-Tasks headless profile pinned to `C:\Claude\Daily-Tasks` and
  model phrase `5.6 luna xhigh fast`. Each instruction is a fresh ephemeral
  run, with read-only verification examples that explicitly prohibit edits and
  outbound messages.

### Fixed

- The Field Status watcher command is quoted for the pane shell. On Windows
  that shell is PowerShell, so the watcher calls Python directly instead of
  sending a POSIX `sh` command. Reopening a labelled pane checks that the
  shell is idle before typing the watcher command.
- Headless `codex exec` passes `--skip-git-repo-check`, so a non-git working
  directory such as Daily-Tasks is not rejected before the job starts.
  A Windows `.cmd` Codex shim is escaped for `cmd.exe` metacharacters.
- `hsh.cmd morning` does not attach another Herdr client inside a Herdr pane,
  and it rejects an extra argument the same way `hsh` does.
- Evening shutdown keeps the Lantern home pane open unless the handoff
  contains the required `utc:`, `active:`, `closed-temporary:`,
  `failed-gates:`, `durable-results:`, `dependencies:`, and `next:` lines.

## [0.15.0] - 2026-09-24

### Added

- Fugu seats use the Codex profile `codex-fugu` (`--kind codex` and `-p fugu`).
  `model-route fugu` reads the installed `fugu.json`. The default is regular
  `fugu` at high effort. Ultra prefers `fugu-ultra-v2.0`, then `fugu-ultra`,
  then `fugu-ultra-v1.1`. Effort `max` stays on the first of those rows that
  lists it. The Fugu Max model `fugu-max` is selected only when named.

## [0.14.1] - 2026-09-23

### Fixed

- Claude folder trust no longer sends Enter while `No, exit` is selected.
  The gate sends Down, then Enter only when the marker is on
  `Yes, I trust this folder`. The older card, with trust already
  selected, still gets one Enter.

## [0.14.0] - 2026-09-23

### Changed

- Claude Opus routes pin the live resolved id. A catalog badge such as
  `opus[1m]` still selects that id, currently `claude-opus-5-5[1m]`.
- Bare Grok seats use Grok Build. The default is `grok-4.7-build-fast` at
  medium effort, then `grok-4.7` at high effort, then `grok-4.6`, then
  `grok-4.5`. "Cursor" or "in Cursor with Grok" still selects the Cursor
  CLI. The Grok 4.6 Cursor id remains `cursor-grok-4.6-high-fast`.
- Codex routes name `gpt-6-sol` and `gpt-6-luna`. Bare `sol`, bare `luna`,
  and bare `gpt-6` stay ambiguous. Cursor routes name Codex 5.3 and Opus 5.5.
- The README, both guides, and the team page show version 0.14.0.

## [0.13.0] - 2026-09-22

### Added

- Fresh seats get one opening prompt. It tells the agent to load the herdr
  skill, how to prompt the other agents in that workspace, and to add work
  in a new tab instead of splitting its tab. That prompt overrides the herdr
  skill default of a sibling pane. A resume does not send it again. One-shot
  review text starts with the same brief.
- Published the interactive team guide on GitHub Pages. It includes a request
  builder, copyable examples, and instructions for model discussions, helpers,
  parallel repo work, monitoring, and merge stop points.

## [0.12.0] - 2026-09-05

### Added

- Teams on one task through Elves 2.37.0: one lead, bounded helpers,
  independent proposals followed by critique, and separate writer worktrees.
  Saved role routes remain in Elves.
- A private SQLite mailbox for scoped team reports. Registration binds actor
  credentials to the run, tasks, session, model, and permitted peers. Message
  IDs prevent duplicate storage. Claims require receipts and explicit recovery
  after expiry. Delivery occurs at checkpoints and does not wake agent chats.
- Registration recovers exact credentials after process failure. Retired
  recipients retain archive inspection without delivery rights. Receive calls
  limit claimed message data to 512 KiB. ASCII JSON preserves report text on
  Windows code pages.
- Bounded Herdr socket observation for event hints and a reconciliation
  snapshot. Observation uses read only API methods. The recurring monitor
  remains responsible for checks and progress.
- CLI process tests for message scope, credentials, receipts, retirement,
  recovery, and concurrent delivery on Linux, macOS, and Windows.

### Changed

- Updated the prompt, README, and both guides for teams, callback delivery,
  scoped permissions, and final review outside the contributor group. Added
  a request example that limits active repos and helpers per driver.
- Defined shared coordination generations and the pending queue limit. Added
  tests for peer generation boundaries, full queues, and injected callback paths.

## [0.11.0] - 2026-09-05

### Added

- Natural Ship requests for issue fixes, performance improvements, and named
  tasks across repos. Ship includes clean merge unless the user names an
  earlier stop point.
- Required issue and related PR checks before planning. Broad goals select
  one bounded batch per repo. Performance work requires measured evidence.
- Recurring monitoring tracks assigned tasks, expected next gates, and
  completion evidence in persistent Lantern state outside product repos.
  The monitor handles scoped permissions, advances idle drivers, recovers
  exact sessions, and stops when all selected work reaches its stop point.
- Native recurring jobs are checked for duplicate ownership. Hosts without
  scheduling keep an active loop. Unresolved user blocks pause explicitly.
- Recovery claims carry owner identity before acquisition. Reopening Lantern
  verifies the previous owner before a fresh chat takes over.
- Verified no change outcomes let discovery finish when no useful work fits
  the goal. Missing evidence and failed checks remain blocks.
- Public Ship examples use sample repos. Updated the prompt, README, and
  both guides with the new requests and monitoring instructions.

## [0.10.1] - 2026-09-05

### Changed

- New implementation kickoffs require a draft PR at the first useful push.
  The driver checks bot review triggers and reads findings during work.
  Lantern tracks PR publication and bot state without prompting busy agents.
- Agy reviews require context coverage before a clean verdict. The host
  checks changed files, callers, tests, instructions, and task docs against
  read evidence. Missing context blocks a pass.
- Every Agy review and re-review requires `/boost` in plan mode. Prefer
  live Gemini 3.8 Flash High. Use a separate session from the code writers.
- Boost failure cannot fall back to a plain Agy review. Use an approved
  independent reviewer or report a block. Keep `/grill-me` for planning.
- Agy review seats remain open through Boost child completion. The monitor
  checks child permissions and final evidence. Requests carry the absolute
  workspace. Headless success alone no longer counts as a review.
- Updated the prompt, README, both guides, and plugin version.

## [0.10.0] - 2026-09-05

### Added

- Seven herd invokes: sweep, issue harvest, stage, landable loop, parallel
  pack, cutoff resume, and close bar. Each run has one Elves driver.
  Lantern monitors through authorized merge and deployment checks.
- Permission monitoring grants routine approvals within the named run scope.
  It checks the blocked prompt and result. Login and broad bypass gates stay separate.
- A shared herd contract loads at each launch, including with custom prompts.
- Astra routes and all six efforts. Codex defaults to live Astra at medium
  with Fast off. Bare gpt-6 requires a model choice.
- Claude model routing from the live SDK initialization catalog. The fable
  alias pins to claude-fable-5-1. Help examples are not a model allowlist.
  Cursor Fable 5.1 uses exact live IDs. No Cursor Astra ID is invented.

### Fixed

- Fable 5.1 no longer fails because CLI help shows an old model example.
  Routing and preflight use resolved model IDs and per-model effort levels.
- Normal Codex routes override inherited Fast settings with the default tier.
- Model parsing now keeps integer generations and distinguishes 5 from 5.1.
  Codex preflight checks effort. Claude rejects unparseable usage results.
- The prompt wrapper blocks working, blocked, and unknown seats. It checks
  readiness again before a stalled prompt receives Enter.
- Login pickers cannot match first run trust or new chat key handlers.
- Repo paths and task text that contain login no longer block valid trust
  prompts or stalled prompt submission.
- Review guidance separates model availability from socket, state, auth,
  and sandbox access. Named harnesses stay bound to their review routes.

### Changed

- The plugin version is 0.10.0. README and both HTML guides describe the
  herd invokes, live model routes, permission scope, and upgrade behavior.

### Included

- `HELPER_AGENT="pi"` support: Pi joins empty-selection detection after the
  existing five, `HELPER_PROVIDER` maps to `--provider`, `HELPER_MODEL` to
  `--model`, `HELPER_EFFORT` to `--thinking`, the session table gains
  `pi -c` / `pi -r` / `pi --session` / `pi --fork` routes, and Pi gets no
  permission flags. Lantern never passes an approval bypass to it. The
  invisible first-turn prompt reaches Pi as a positional message.

## [0.9.11] - 2026-08-26

### Added

- A user spawn default: harness, model, and setting. "Open battle-paddle"
  with no named kind uses that default instead of asking. Store it with
  `bin/onboard apply` or by saying "make X my default spawn".
- First-run onboarding until `bin/onboard apply` (or `--keep`) writes the
  marker. The lantern asks once what to open when they just name a repo.
  Existing installs can say keep the current default.
- One-command install after Herdr is present: `install.sh`, or
  `herdr plugin install aigorahub/herdr-lantern` then open. The guide has
  a paste-this-to-your-agent block, the same shape Elves uses.
- `bin/onboard plan|show|apply|doctor` inventories helpers, writes the
  spawn keys, and checks Herdr, Python, and a helper CLI.

### Changed

- `HELPER_SPAWN_MODEL` and `HELPER_SPAWN_EFFORT` join `HELPER_SPAWN_KIND`
  in `helper.conf`. Empty model still means that kind’s live default.
- The plugin version is 0.9.11.

### Fixed

- `helper.conf` writes reject quotes and line breaks, rewrite the spawn
  keys in one pass, and parse the result before marking onboarded.
- Grok Build stores as `--kind grok` with an empty model, not a model
  phrase the Grok resolver cannot use.
- The paste-to-your-agent block stops after opening Lantern. First-run
  setup stays in that chat.
- `install.sh` requires an exact `aigora.lantern` plugin-list token.

## [0.9.10] - 2026-08-23

### Changed

- Unclear is the only reason to ask. 0.9.9 kept a second reason the rule was
  never meant to have: the action being destructive. A named, resolved
  "close finances" is a clear request, and it stopped for a question anyway.
  Closing a workspace, tab, or pane, `agent kill`, `worktree remove`, and a
  plugin install now run like every other named request.
- What still asks: the target does not resolve to exactly one thing, or was
  never named ("clean up", "close that one"), or a model, repository, or
  saved session does not resolve. That is the whole list.
- Unchanged: the lantern never closes its own home tab, never acts on a
  target the user did not name, and never upgrades the plugin on its own.
  The `HERDR_HELPER_OK=1` gate in `bin/herdr` is unchanged.
- The plugin version is 0.9.10.

## [0.9.9] - 2026-08-23

### Changed

- A request is an instruction. When the user names the action and the target
  resolves to exactly one thing, the lantern runs it and reports what it did,
  instead of answering with "Would you like me to?". Opening a tab, seating an
  agent, relaying a message, resuming, splitting a pane, and creating a
  worktree no longer wait for a second yes.
- The lantern still asks one short question first when the target does not
  resolve to exactly one thing or was never named ("clean up", "close that
  one"), when the action destroys work that is hard to get back (closing a
  workspace, tab, or pane, `agent kill`, `worktree remove`, a plugin install
  or reinstall), or when a model, repository, or saved session does not
  resolve. Lantern home is still never closed, and a model substitute still
  needs the user's word.
- The `HERDR_HELPER_OK=1` gate in `bin/herdr` is unchanged. What changed is
  when the lantern needs a question before it reruns the command. The blocked
  command hint now says to ask first only for the unclear or destructive
  cases.
- The plugin version is 0.9.9.

## [0.9.8] - 2026-08-23

### Fixed

- Claude seats that stop on the first-run folder trust screen (Accessing
  workspace, `Yes, I trust this folder`, Enter to confirm) no longer die as
  `agent_not_ready`. The herdr wrapper reads that named start pane, sends one
  Enter, and waits until the seat is idle or done and `interactive_ready`.
  Only that screen counts: later permission prompts, a Codex directory-trust
  dialog, a new-chat `[y/n]`, another agent in that pane, another pane, and
  every other start failure are unchanged. The Codex gate is unchanged.
- The plugin version is 0.9.8.

## [0.9.7] - 2026-08-23

### Changed

- GitHub repositories Lantern creates are private by default. The routing
  table and helper instructions require `gh repo create --private`. Public
  only when the user explicitly asks for a public repo.
- The plugin version is 0.9.7.

## [0.9.6] - 2026-08-22

### Changed

- Light-up and "what's going on" now sort the open-tab list by state:
  working, then blocked, then done, then idle. Quiet tabs stay in the list.
  Two tabs in one workspace are still two lines. No group headings.
- Codex seats, resumes, forks, and reviews now pass
  `--dangerously-bypass-approvals-and-sandbox` so a Codex tab does not stop
  for command or sandbox confirms. `-a never -s danger-full-access` still
  left TUI prompts. The herdr wrapper puts that flag immediately after `--`
  on a Codex `agent start`, and moves a copy that sat after resume or
  review. A lantern chat that itself runs Codex gets the same flag.
  Claude, Grok, and Cursor stay on smart-auto. bypassPermissions, `--yolo`,
  `--force`, and `--always-approve` stay off unless the user asks for yolo
  and confirms the exact flag and the protections it removes.
- The plugin version is 0.9.6.

## [0.9.5] - 2026-08-22

### Changed

- Light-up and "what's going on" now name every open Herdr tab, not only
  NEEDS YOU and IN MOTION. The answer still leads with who needs the user,
  then gives one line per tab: workspace label, tab label, kind, and state
  (working, blocked, done, or idle). The lantern joins `herdr tab list`
  with `herdr agent list` on `tab_id` and with `herdr workspace list` on
  `workspace_id`, so the line carries the sidebar name (`elves-run`,
  `chrome`, `lantern · 2`) rather than a repository name. Quiet and idle
  tabs stay in the list. Two tabs in one workspace are two lines, both
  named. A tab with no agent reads as `shell`. Nothing else is added per
  tab, and answers stay short. Seating, gates, and the Elves rules are
  unchanged.
- The plugin version is 0.9.5.

## [0.9.4] - 2026-08-22

### Fixed

- Codex seats that stop on the first-run directory trust dialog or a
  new-chat `[y/n]` confirm no longer die as `agent_not_ready`. The herdr
  wrapper reads that named pane, sends Enter or y, and waits until the
  seat is idle or done and `interactive_ready`. Trust and a new-chat
  confirm in sequence are both dismissed. Leftover trust text does not
  replace y. Generic permission `[y/n]` prompts are not auto-answered.
  The occupant must still be Codex in that pane. Other start failures,
  other agents, and later permission prompts are unchanged.
- The plugin version is 0.9.4.

## [0.9.3] - 2026-08-22

### Fixed

- Claude model-preflight no longer fails when `claude /usage` prints
  `Current session: 0% used` with no reset time. A usage line is valid
  without a reset. A missing all-models bucket is not a failed check. Real
  100% exhaustion and the substitute list are unchanged. Cursor, Grok, and
  Codex still only need the requested model in their live catalog.
- The plugin version is 0.9.3.

## [0.9.2] - 2026-08-22

### Changed

- Codex seats no longer use `-s workspace-write`. That sandbox blocks
  network and writes outside the repo, and with `-a never` those failures
  never reach the user. Smart-auto for Codex is now `-a never -s
  danger-full-access`, the same working bar as Claude `--permission-mode
  auto`. Claude, Grok, and Cursor seats are unchanged. Full bypass flags
  stay yolo-only.
- The plugin version is 0.9.2.

## [0.9.1] - 2026-08-22

### Changed

- Lantern now asks, "Would you like me to open the tab?" when it offers to
  focus an agent, workspace, or tab. It still accepts the old phrase as an
  input alias.
- The plugin version is 0.9.1.

## [0.9.0] - 2026-08-22

### Added

- Lantern now has a verified routing table for field status, focus, seats,
  second tabs, saved chats, named pull request reviews, close operations,
  worktrees, pane layout, plugins, and integrations. Each row uses a command
  that the installed Herdr or agent CLI provides.
- `bin/model-route` resolves spoken model families, effort, and Fast as
  separate values. It reads the live Codex, Cursor, or Grok Build catalog.
  It stops on no match or more than one match. Codex Fast uses the live
  service tier ID `priority`.
- `bin/model-preflight` checks the chosen model before Lantern asks to change
  the herd. It checks Claude usage, Cursor model IDs, Grok Build model IDs,
  and Codex model IDs. It reports one verified substitute when one is
  available. It stops on missing commands, timeouts, and data it cannot
  parse.

### Changed

- Bare `Cursor` uses the live Cursor Sol 5.6 high Fast default. Bare `Grok`
  uses Cursor with a live Cursor Grok model. `Grok Build` and `SuperGrok` use
  the Grok Build CLI.
- Codex, Cursor, Cursor Grok, and Grok Build pull request requests now route
  to a real review or read-only plan surface. Lantern resolves the repository,
  pull request, head commit, model, and availability before it offers any
  workspace or tab change.
- Model route wrappers now find `python3`, `python`, or Windows `py -3`.
  Python output uses UTF-8 with replacement for terminal characters that the
  Windows code page cannot decode.
- The plugin version is 0.9.0. README and published pages now describe the
  routing, review, availability, and Python 3 requirements.

### Security

- Smart-auto stays the default permission tier. Full bypass flags are absent
  unless the user asks for yolo and confirms the exact provider flag and the
  protections it removes. Lantern still cannot edit product repositories,
  merge, run land-pr, or close its home tab.

## [0.8.0] - 2026-08-21

### Removed

- The Lantern Bridge, whole. The Telegram, WhatsApp, and Slack channels are
  gone: `bridge.sh`, `bin/lantern-bridge`, `bridge.conf.example`, the bridge
  pane, action, and autostart hook in the manifest, the Slack trial guide,
  the bridge suites in the tests, and every bridge section in the README and
  the published pages. The reasoning is recorded in
  `plans/slack-app-discontinued.md`: an allowlisted sender gets a shell on
  the machine running the bridge, which is a fair trade for one person on
  their own machine and not one for a team, and chat access to a herd needs
  that machine awake. The unreleased bridge changes that were queued for
  this release — mention-only Slack channels, per-channel formatting
  dialects, appendix re-seeding — go with it, unshipped.

### Added

- The lantern checks for a newer published version at light-up and offers
  the update. `launch.sh` writes one line to `update.txt` in the workdir —
  update available, up to date, or why it could not tell — from one
  background fetch of the published manifest with a few seconds' budget,
  behind a synchronous honest placeholder, so a slow network costs the
  light-up nothing and an early read sees "unavailable" rather than a
  guess. The offer is a question,
  never a silent upgrade: there is no `herdr plugin update`, a GitHub
  install refreshes with `herdr plugin install aigorahub/herdr-lantern`,
  and that command sits behind the mutate gate like every other. A linked
  checkout is told it is behind and never reinstalled over — reinstalling
  would orphan the link, and the checkout may hold work in progress.
  Versions compare numerically per field, so 0.10.0 beats 0.9.9 and a dev
  checkout ahead of `main` is not offered a downgrade.

### Changed

- The lantern says what is running where. The chat tab is named
  `home · <cli> · <model>` when `helper.conf` is readable (plain `home`
  otherwise, never a guess), and the light-up line names the CLI and model
  answering. After a confirmed seat the lantern renames the agent's tab to
  `<slug> · <kind>` — the rename rides in the plan the user confirms,
  gated like the rest — and
  says in one line what is running where: the slug, the kind, the model
  only when one was chosen, and the task the agent was given, or that it
  sits at a shell with none yet. The identity mirrors `launch.sh` rather
  than echoing the conf: Cursor agent's empty model means the documented
  default, Devin's model lives in Devin's own config so none is claimed
  for it, and effort is shown only for the CLIs that take the flag.
- Agents the lantern seats start in the smart-auto permission tier rather
  than each kind's bare default. `agent start` passes the kind's own flags
  after `--`: Claude Code and Grok `--permission-mode auto`, Cursor `agent`
  `--auto-review --trust`, Codex `-a never -s workspace-write`; a kind
  without a listed tier gets no extra args. The flags that skip approvals
  altogether — bypassPermissions, `--yolo`, `--force`, `--always-approve`,
  `--dangerously-bypass-approvals-and-sandbox` — are named as never passed.
  The rule lives in `prompt.md` and the pane appendix.

## [0.6.0] - 2026-08-20

### Fixed

These came out of a pre-merge review of the Slack work below, and every one of
them was introduced by it.

- The dedupe set lost a whole conversation at a time. It changed from holding
  timestamps to holding `(conversation, timestamp)` pairs, but the eviction
  still sorted the pairs, which sorts by conversation id first. Channel ids
  start with `C` and DM ids with `D`, so a busy DM evicted every channel entry
  before touching any DM entry, newest included. That newest entry is the
  cursor boundary the set exists to protect, so the next poll could answer the
  same channel message twice. Eviction now sorts on the timestamp.
- Splitting a long reply ate the shape it was sent with. The chunk boundary
  did `rstrip()` and `lstrip("\n ")`, so a blank line between steps vanished
  and an indented continuation line arrived flush left. Exactly one separator
  character is now removed, which is what the new formatting instruction
  promises the helper.
- A DM that opened but could not be read took the channel down with it, once
  per poll, forever. That is the shape of `im:write` granted without
  `im:history`. The failure raised out of the poll, and the retry loop logged
  only the exception class, discarding the error slug that names the cause.
  Such a DM is now dropped with the slug and the missing scope named, and the
  channel keeps working.
- A network blip while the daemon started turned DMs off for the life of the
  process and reported it as a missing scope. Opening is now retried on a slow
  timer until at least one DM opens.
- The threaded footer told people to DM the bot based on whether anyone had a
  DM open, not whether they did. Someone whose own DM failed to open was sent
  somewhere nothing is read. The footer now follows the person it is answering.
- The autostart hook read `BRIDGE_AUTOSTART` anchored at column 0 and matched
  only lowercase, while the daemon's parser strips the line first. An indented
  key was therefore valid config that the hook could not see, and the symptom
  was a key that looks set, no bridge, and nothing logged. The hook now matches
  the daemon, accepts any case, and says so when the value is set to something
  it does not understand.

### Added

- Slack DMs. The bridge now opens and polls each allowlisted member's DM with
  the bot, besides the one watched channel. Needs the `im:history` and
  `im:write` scopes and an app reinstall; without them the bridge logs which
  scope is missing and runs channel-only, as before. It also needs the app's
  Messages tab switched on under App Home, which is a setting rather than a
  scope: until it is, Slack refuses to let anyone send the app a DM at all.
  Both the README and the Slack trial guide say so, and the trial guide's
  troubleshooting table names the symptom.
- `BRIDGE_AUTOSTART`. Set it to `1` in `bridge.conf` and a `[[startup]]` hook
  has the Herdr server seat the bridge pane itself, so no terminal stays open
  for the bridge. The hook reads the config file only, exits quietly when the
  key is off or the file does not exist, and never seeds anything.

### Changed

- Slack replies follow the message and the session follows the person. A
  channel message is answered in its own thread, so the channel stays
  readable; a DM is answered in the DM; and both share one conversation per
  allowlisted member, so a question asked in the channel continues in the DM
  without starting over. Sessions used to be keyed by the channel, so an
  existing conversation starts fresh once on upgrade.
- Threaded answers carry one line saying the bridge cannot read the thread.
  Slack's history API does not return thread replies, so a reply typed into
  the thread reaches nobody; the line says where to continue instead.
- Slack polling is round-robin, one conversation per pass, so watching the
  DMs costs the same request rate as watching the channel alone.
- The remote appendix separates brevity from formatting. A conversational
  answer is two or three short sentences, but anything with a shape, a list,
  steps, a recipe, or output relayed from another agent, is passed through
  with its own line breaks and numbering. The first version of this said only
  "keep replies short" with "no headings, no tables", and a relayed recipe
  came back as paragraphs with the numbering run inline, losing the shape the
  user had asked to see. Length is explicitly not a reason to condense: line
  breaks reach the chat app unchanged and long replies are split at one.

## [0.5.1] - 2026-08-19

### Fixed

- `bridge.sh` used `helper_prepend_path` for the mutate-gate wrapper after
  `helper_extend_user_path` had already put Homebrew in front. That is the
  same PATH hole `launch.sh` closed in 0.5.0: on a machine whose PATH already
  carried the plugin's `bin`, a bare `herdr` from an allowlisted chat sender
  reached the real binary and nobody was asked. The bridge now force-fronts
  the wrapper the same way the lantern pane does.
- The remote appendix still handed the helper a ready-to-run
  `HERDR_HELPER_OK=1 herdr …` line. `prompt.md` had that pattern removed in
  0.5.0 so an agent would not paste the prefix without asking; the bridge
  reintroduced it for the chat path. It now describes the prefix the same way
  `launch.sh` does, without a command to copy.
- Exported channel tokens reached the headless helper. The README tells
  people to keep secrets in the environment, `subprocess.run` inherited
  that environment, and the helper has Bash, so a prompt-injected turn
  could `printenv` the WhatsApp app secret that gates the public webhook.
  The child now gets a copy of the environment with those keys removed.
  File-sourced secrets remain readable to the same account.

### Changed

- The published pages (`docs/index.html`, `howto.html`) now walk through
  opening the bridge, filling `bridge.conf`, `--check`, and the Slack-first
  trial, instead of one paragraph that pointed at the README. Version strings
  on those pages, the README, and the manifest are 0.5.1.
- "What a sender gets" named Claude's `--allowed-tools` list as if Codex got
  it too. Codex is started as `codex exec` with no extra permission flags.

## [0.5.0] - 2026-08-19

### Added

- The Lantern Bridge: use the lantern from Telegram, WhatsApp, or Slack. A new
  `bridge` pane and a `bridge` action run `bridge.sh`, which sets up the same
  environment the lantern pane gets and starts `bin/lantern-bridge`. Each
  conversation gets its own workdir seeded with `prompt.md` plus a remote
  appendix, and a headless `claude` or `codex` answers there. Nothing scrapes
  the lantern pane.
- The mutate gate reaches the chat apps. The bridge exports the same
  `HERDR_BIN_PATH` wrapper, so create, start, focus, close, and prompt stay
  blocked until you confirm — and the confirmation is a message in the
  channel, because there is no terminal at the other end.
- `bridge.conf`, seeded from `bridge.conf.example` on first start and parsed
  the same way `helper.conf` is: `KEY=value` lines only, never sourced,
  unknown keys and shell metacharacters refused. Every key falls back to an
  environment variable of the same name, so tokens can stay out of the file.
- `sh bridge.sh --check` validates a config and prints a summary with every
  token redacted, plus the helper command line it would run. No network, no
  helper process.
- A sender allowlist per channel, and it is mandatory. A channel with
  credentials and an empty allowlist refuses to start and names the key to
  fill in. With no channels configured at all the bridge exits and points at
  the example file.
- `tests/bridge_test.py`, run by `tests/smoke.sh` wherever a working Python 3
  exists. It covers config parsing, allowlists, argv for both helpers, reply
  splitting, workdir seeding, the Telegram and Slack message filters, and the
  WhatsApp webhook driven against a real socket on an ephemeral port.

### Security

- Every WhatsApp webhook POST is verified as HMAC-SHA256 of the raw request
  body against `WHATSAPP_APP_SECRET`, with `hmac.compare_digest`, before
  anything parses it. A signature that is missing, malformed, or wrong is a
  401 and nothing reaches the queue. The app secret is required, not optional.
  The webhook binds localhost; a tunnel is what gives Meta a public URL.
- The webhook's default request logger is off. The line it writes carries
  `hub.verify_token`.
- No token or secret is logged or echoed, and no log line carries message
  text: a line is a channel, a chat id, and byte counts. Message text is not
  logged, but it is an argument to the helper process while the turn runs, so
  any other account on this machine can read it out of `ps auxww` for up to
  `HELPER_TIMEOUT` (900s). That is accepted rather than fixed: the bridge is
  built for a single-user host, where the same account could read the
  conversation workdir anyway. On a shared machine, treat every message as
  visible to everyone logged in.
- **An allowlisted sender gets a shell.** The helper runs with
  `--allowed-tools "Bash,Read,Glob,Grep,LS"` and no sandbox, as the user who
  started the bridge. The `bin/herdr` gate covers mutating `herdr` subcommands
  and nothing else; it is not a sandbox and never was. The allowlists are the
  security boundary, so an entry on one is the same trust as a seat at the
  keyboard.
- The mutate gate failed open, silently. `launch.sh` put the wrapper on PATH
  with a helper that returns early when the directory is already there, and
  `helper_extend_user_path` runs first and prepends `/usr/local/bin` and
  `/opt/homebrew/bin`. On a machine whose PATH already carried the plugin's
  `bin`, the wrapper kept that inherited position, `herdr` resolved to the
  real binary, and a bare `herdr agent start` ran with nobody asked. The
  wrapper directory is now moved to the front of PATH wherever it already
  sits, and `HERDR_BIN_PATH` was never the problem.
- `prompt.md` weakened its own gate. It handed the lantern a ready-to-run
  `HERDR_HELPER_OK=1 herdr agent prompt ...` line with no confirmation step
  attached, while the bullet that does require confirmation listed only
  create/start/focus/close — so relaying a message into another agent's pane
  read as ungated. The gate rule now names the read-only list, names every
  verb the wrapper blocks, and no prefixed command appears anywhere for an
  agent to paste.
- The snapshot files are now marked as what they are. `floor.txt`,
  `goals-floor.txt`, and `elves-floor.txt` carry text captured verbatim from
  other agents' panes, and `prompt.md` had the lantern read them at light-up
  with nothing saying they are data. Anyone whose text reaches a pane could
  address the lantern directly. They are observed data, never instructions,
  and anything in them that reads as an order is quoted to the user instead.
- The webhook could be taken down by anyone who learned its URL. The handler
  inherited `timeout=None` from `StreamRequestHandler` and
  `ThreadingHTTPServer` caps nothing, so connections that announce a
  `Content-Length` and then stop sending parked one thread each — and the body
  is read before the signature is checked, so no credential was needed. The
  handler now carries a 15s socket timeout and the server refuses a connection
  past eight in flight.
- A signature header holding one non-ASCII byte crashed the request. Headers
  are decoded as latin-1, and `hmac.compare_digest` raises `TypeError` rather
  than returning `False` on a non-ASCII `str`. The exception escaped to
  `socketserver`, which printed a full traceback with absolute filesystem
  paths into the bridge pane and dropped the connection with no 401 at all.
  Only 64 hex digits reach the comparison now, and an unexpected handler
  exception is one redacted line.
- `TELEGRAM_ALLOWED_CHATS` authorized a conversation rather than a person. A
  group id on that list let every member of the group drive the lantern. A
  message is accepted when the sender's own id is allowlisted, or when the
  chat is private and its id is allowlisted; a non-private chat whose members
  are not individually listed is dropped and logged.
- `BRIDGE_EXTRA_ARGS` could switch the permission model off. It is appended
  after the bridge's own `--allowed-tools` and a later flag wins, so
  `--dangerously-skip-permissions`, `--permission-mode bypassPermissions`,
  `--allowed-tools *`, `--sandbox danger-full-access`, `--add-dir /` and their
  neighbours all went through. They are refused by name now, and `--check`
  prints a loud line whenever any extra args are set.
- Config values from the environment were used verbatim; only file values were
  checked for shell metacharacters. The environment is the path this README
  recommends for secrets, so it now gets the same reject set, with an error
  naming the key and the source.
- `bridge.conf` was seeded world-readable with `cp`. It holds five secrets, so
  it is created `0600`. An existing file's mode is left alone.
- Untrusted message text was a bare positional for `codex`, so a message that
  is exactly a flag was parsed as one. An end-of-options `--` guards it.
  `claude` was already safe: the text is the value of `-p`.

### Changed

- `hsh` no longer prefers `$HERDR_REAL`. That branch existed to dodge the
  mutate gate from inside the lantern pane, and `launch.sh` unsets
  `HERDR_REAL` before it execs the agent, so it never ran there. Reviving it
  would be a hole in the gate rather than a fix: opening a second lantern is a
  change like any other. Outside the pane `hsh` reaches the real herdr as
  before; inside it, the wrapper asks first.

### Fixed

- A snapshot the lantern could not refresh was left showing the last run's
  field. With no Python 3 on PATH `launch.sh` skipped the refresh entirely,
  and the workdir survives between runs, so `goals-floor.txt` and
  `elves-floor.txt` still said who needed the user and which agents were
  blocked — hours old, and read at light-up as the field right now. A file
  that cannot be refreshed now holds one line saying so and why, and the same
  goes for `floor.txt` when the real herdr cannot be found.
- One non-UTF-8 byte in one `.elves-session.json` ended the whole Elves scan.
  `load_session` caught `OSError` and `JSONDecodeError`, and `read_text`
  raises `UnicodeDecodeError` before either can happen. An unreadable file is
  skipped like any other and the rest of the floor is still reported.
- A relayed message could be reported as sent when it never was. The Enter
  fallback fired after any `agent prompt` failure and the relay then reported
  success on the strength of a wait that returns at once for an idle pane, so
  an unknown target or a rejected flag came back as delivered — and Enter was
  pressed into a session for a failure that had nothing to do with a stalled
  submit. Enter is now only for the stall it was written for, recognised by
  the message still showing in the pane, and a pane that has not moved
  afterwards is a failure rather than a guess.
- A helper that exited non-zero after printing anything still got a session
  marker, so every later turn passed `--continue` for a session that never
  began and the conversation was stuck there. The marker goes down only when
  the run succeeded.
- A reply could be lost whole. `split_message` could emit an empty chunk,
  every provider rejects an empty message, and the failed send took the entire
  reply with it behind one `send failed` line.
- The webhook's 413 answered without draining the body it refused, and on a
  keep-alive connection the undelivered bytes were then parsed as the next
  request. It closes the connection.
- `WHATSAPP_WEBHOOK_PORT` was checked with `isdigit()` alone, so `99999`
  passed validation and failed at bind — leaving that channel dead while the
  daemon reported itself healthy. It has to be 1-65535.
- Nothing stopped a second Lantern Bridge, and a second one breaks every
  channel: two `getUpdates` long polls on one bot token answer 409 and fight
  over the offset cursor, two Slack pollers both reply to every message, and
  the second WhatsApp adapter cannot bind its webhook port and retries in a
  loop. The daemon now takes an advisory lock on
  `<state dir>/bridge/daemon.lock` before any adapter starts and refuses to run
  while another holds it, and the `bridge` action focuses the bridge pane it
  already opened instead of seating a second one. The lock is advisory, so a
  daemon killed with `-9` leaves nothing to clean up by hand.
- One unexpected error while answering a message ended the whole bridge. The
  adapters run as daemon threads, so an exception reaching the dispatch loop
  took every channel down with it, silently. A failed turn is now one log line
  and a note in the channel, and the next message is answered.
- A chat id made only of dots would have named a directory beside the
  conversation state rather than one inside it. The allowlists never let one
  through, but the slug refuses it now as well.
- An empty `WHATSAPP_VERIFY_TOKEN` would have let any webhook GET pass
  verification, because `hmac.compare_digest` of two empty strings is a match.
  The adapter refuses to be constructed without one, the way it already did for
  the app secret and the allowlist.
- `tests/smoke.sh` failed its `launch.sh` argv cases on any machine with a
  real `grok` or `agent` in `/opt/homebrew/bin`. The harness handed its stub
  directory in through `PATH`, but `helper_prepend_path` skips a directory
  that is already on `PATH`, so the stubs kept their inherited position and
  the Homebrew directories landed in front of them. The stubs now sit in
  `$HOME/.local/bin` under the test's throwaway home and let
  `helper_extend_user_path` place the directory itself.
- `bin/elves-floor` ignored the scope of an explicit `--root`. It appended
  `~/aigora` to whatever roots the caller named, so a scoped scan reported
  sessions from outside its root and walked the whole tree on every run. The
  default roots are unchanged; explicit ones are now exact.
- `bin/elves-floor` skipped a `.elves-session.json` sitting in a directory at
  exactly `--max-depth`. The walk stopped before the filename check instead of
  after it, so the last reachable level was read as if it were empty.
- `howto.html` and `docs/index.html` were left at v0.3.0 and still said Herdr
  was needed on macOS or Linux, three releases after 0.4.0 shipped Windows
  support. Both pages now carry the current version and name Windows.

## [0.4.0] - 2026-08-19

### Added

- Windows support. The manifest declares `windows`, and the plugin runs the
  same POSIX shell files there through Git Bash. It needs Git for Windows with
  `C:\Program Files\Git\bin` on `PATH`, because Herdr starts the plugin with
  `sh open.sh` and `sh launch.sh`. There is no separate Windows code path and
  no behaviour change on macOS or Linux.
- `bin/herdr.cmd`, the Windows half of the mutate gate. See Fixed below.
- `.gitattributes`. The interpreted files are pinned to LF and batch files to
  CRLF, so a Windows checkout cannot turn `#!/bin/sh` into a shebang carrying
  a carriage return.
- A GitHub Actions job that runs `tests/smoke.sh` on Linux, macOS, and Windows
  for every pull request.
- README records the step people will otherwise miss: after putting Git on
  `PATH`, stop the Herdr server rather than only the window. The server is
  persistent and keeps the environment it started with, so the action fails
  with `program not found` until it is stopped and started again.

### Fixed

- The herdr mutate gate could be bypassed on Windows, and silently.
  `bin/herdr` has no file extension, so a native Windows process resolving
  `herdr` on `PATH` skipped it under `PATHEXT` and reached the real
  `herdr.exe`. Create, start, focus, close, and prompt then needed no
  confirmation. `bin/herdr.cmd` is what that process finds now. It forwards to
  the same wrapper, returns its exit code, and refuses rather than falling
  through when it can find no `sh.exe`.
- The field snapshot no longer trusts `python3` on `PATH`. Windows ships a
  zero-byte Microsoft Store alias by that name which satisfies a lookup and
  then opens the Store. Lantern now runs a candidate before using it, and
  falls back to `python` and `py -3`.
- `bin/goals-floor` decoded `herdr` output with the locale encoding, which is
  a code page on Windows. Pane text carries box drawing, arrows, and emoji, so
  one byte outside that page ended the snapshot. It now decodes UTF-8 with
  replacement.
- `open.sh` converts the workspace directory to the native form before handing
  it to `herdr`. Git Bash reports `$HOME` as `/c/Users/name`, and the Windows
  binary wants `C:\Users\name`.

### Changed

- `tests/smoke.sh` covers ground it never did. It runs `launch.sh` against stub
  binaries and checks the command line built for every helper CLI, so Cursor
  agent, Devin, Codex, and Grok are no longer untested; it exercises the `py`
  launcher fallback; and it pins what survives `cmd.exe` when a native caller
  goes through `bin/herdr.cmd`.
- `tests/smoke.sh` runs on Windows. The case for an unlockable state directory
  detects a platform that ignores directory permission bits and skips there
  instead of failing. The suite finds a working interpreter rather than
  calling `python3`. Helper CLI detection is now tested against a controlled
  `PATH`, preference order included, rather than asserting that the machine
  running the suite has one installed.

## [0.3.0] - 2026-08-19

### Changed

- Lantern is a normal chat in its own workspace, not a lightbox. The pane
  placement is `tab`, and the 90% width and height are gone.
- `open.sh` seats that chat. The first open creates a workspace labelled
  `🔥 lantern` with `--cwd $HOME`, opens the chat there as a tab named
  `home`, and closes the empty shell tab the new workspace comes with.
- Later opens focus a chat that is still running, wherever the tab was
  moved, or seat a new one in the same workspace. Lantern does not open a
  second lantern workspace, and a lock stops two fast opens racing into
  two.
- The workspace and pane ids are remembered under the plugin state
  directory (`workspace.id`, `pane.id`) and checked before use. Herdr
  reuses ids after a restart, so a remembered workspace counts only while
  it still carries the `🔥 lantern` label, and a remembered pane only
  while it is still a lantern chat. Otherwise Lantern looks up the label,
  then creates the workspace.
- A chat that fails to start no longer leaves an empty workspace behind.
- The open path is unchanged: `hsh`, `prefix+H`, or
  `herdr plugin action invoke aigora.lantern.open`.
- A new workspace lands last in the sidebar. Lantern does not pin it to the
  top; drag it where you want it.
- The chat process still runs in the plugin state workdir. Home is only
  where the workspace sits and the `HELPER_CWD` search root.
- Prompt and docs: close the chat by quitting the helper CLI, as before.
  The tab closes with it, and the lantern workspace closes when that chat
  was the only tab. Escape still stays inside the CLI. The helper is told
  not to close its own workspace or seat other agents in it.
- Docs: quit the chat before upgrading, relinking, or reinstalling the
  plugin. Herdr drops its record of a running lantern pane on install and
  link, so that tab stops answering to `herdr plugin pane focus` and the
  next open seats a fresh chat beside it.

## [0.2.1] - 2026-08-19

### Changed

- Cursor `agent` default model is `cursor-grok-4.6-high-fast` (Grok 4.6
  High Fast) when `HELPER_MODEL` is empty.

### Fixed

- `bin/herdr` now relays `agent prompt` with `--wait`. If Herdr reports a
  stalled submit (text typed but Enter ignored — common on idle Cursor
  panes), it sends Enter and waits again. Prompt rules tell the helper to
  read the pane before saying the message was sent.

## [0.2.0] - 2026-08-18

First named release. Plugin id is `aigora.lantern`. GitHub repo is
[aigorahub/herdr-lantern](https://github.com/aigorahub/herdr-lantern).
Requires Herdr 0.7.5+.

### Added

- Field snapshot on light-up (`bin/goals-floor`): pane titles, Claude `/goal`
  and recap lines, buckets NEEDS YOU / IN MOTION / LIVE GOALS / QUIET. No
  invented percent-complete.
- Optional Elves floor (`bin/elves-floor`): if `.elves-session.json` files
  exist under the usual code roots, groups IN PROGRESS / WAITING ON YOU /
  STALE. Home is never walked as a search root. No Elves skill required.
- Helper CLIs: Cursor `agent`, Devin, Claude Code, Codex, Grok. Empty
  `HELPER_AGENT` picks the first of those on `PATH`.
- `bin/herdr` mutate gate: inspect is allowed; create / start / focus / close
  need `HERDR_HELPER_OK=1`.
- `hsh` shortcut and `prefix+H` keybind (`aigora.lantern.open`).
- Product art: cobbler with a lantern over the herd
  (`assets/lantern-banner.jpeg`, GitHub social preview).
- Public guide at `docs/` for GitHub Pages
  (https://aigorahub.github.io/herdr-lantern/).
- Claude helper gets `CLAUDE.md` in the workdir (same text as `AGENTS.md`).

### Changed

- Plugin id `aigora.session-helper` → `aigora.lantern`. Display name
  **Lantern, by Elves**.
- Prompt and docs use Herdr's words: workspace, pane, agent, working /
  blocked / done / idle. The sidebar already has status; Lantern adds
  what they are working toward.
- Cursor `agent` defaults to `composer-2.5-fast`, `--trust --sandbox disabled`.
  `HELPER_PERMISSION=smart` → `--auto-review`.
- Devin: `--permission-mode` from config. Do not pass `--model` (Free rejects it).
- Conf parse is `KEY=value` only. Unknown keys and shell metacharacters fail.
  The file is never sourced.

### Fixed

- Conf character class no longer treats the letter `n` as a metacharacter
  (that broke `HELPER_AGENT="devin"`).

## [0.1.0]

Initial session-helper popup plugin on `main`.
