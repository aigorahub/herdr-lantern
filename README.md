# Lantern, by Elves

![Lantern, illuminating your herd](assets/lantern-banner.jpeg)

**v0.24.0** is a [Herdr](https://herdr.dev) plugin (`aigora.lantern`).

From the team that brought you [Elves](https://github.com/aigorahub/elves).

**[Use Lantern teams](https://aigorahub.github.io/herdr-lantern/teams.html)**
for parallel repo work, model discussions, and drivers with helpers. The guide
includes copyable examples and a request builder for work through review and merge.

Herdr manages the herd. The herd is in the field. Lantern illuminates
the field: who needs you, what they are working toward, jump to a pane,
start a new agent. The sidebar already marks working, blocked, done, or
idle. This plugin does not replace Herdr or wrap the agent CLIs.

It opens as a chat tab in its own Herdr workspace and starts the helper CLI
you already use (Cursor `agent`, Devin, Claude Code, Codex, or Grok). That
CLI drives `herdr`.

Requires Herdr **0.7.5+** and Python 3.9 or newer on macOS, Linux, or
Windows. Model routing accepts `python3`, `python`, or the Windows `py -3`
launcher. Windows also needs Git for Windows. See [Windows](#windows).

| Lantern needs | For | When it's missing |
| --- | --- | --- |
| Herdr 0.7.5+ | everything | The install stops. |
| Python 3.9+ (3.11+ for two usage rows) | everything | Lantern's tools say Python 3 was not found. Below 3.11, the OpenAI and Fugu usage rows say they need Python 3.11, which reads Codex's settings files. |
| The CLI you chat with | the chat tab | Lantern says the agent program is not on `PATH`. |
| CodexBar CLI 0.74.0 | Grok usage on macOS and Linux | Plan Usage installs it once by itself. If that fails, the row says to ask Lantern to install it. |
| The Fugu profile's API key | the Fugu usage row | The row says the Sakana API key is missing. |

## Community explainer

[Watch the community explainer](https://github.com/user-attachments/assets/97e63ab1-f1c0-47db-8e22-41e8237bfe07)
by [salmonumbrella](https://github.com/salmonumbrella). It covers the Herdr
workspace model, Lantern readouts, agent routing, teams, and daily workflows.
The video describes version 0.18.0. Its plan usage values are illustrative.
See [the contribution](https://github.com/aigorahub/herdr-lantern/issues/77)
for context. Use the current instructions below for setup.

## Herdr desktop app

The desktop app uses `hc` and `herdr-app`. It has a separate Lantern entry
point. The desktop app is supported on macOS and Linux. Windows desktop
support is experimental. The legacy plugin stays supported on every platform.

From this checkout, with the app open:

```sh
sh bin/lantern-app open
```

On macOS or Linux, `sh bin/lantern-app install` adds `lantern-app` to
`~/.local/bin`. With that folder on your `PATH`, run `lantern-app open` from
any folder.

On Windows, keep Python and Git Bash on your `PATH`. From Command Prompt in
the checkout, run `bin\lantern-app.cmd install`.
With `%USERPROFILE%\.local\bin` on your `PATH`, run `lantern-app.cmd open`.
Use `bin\lantern-app-read.cmd` for the Windows read model.

This opens a native Lantern chat in the first space. The right column has
three equal panes in this order:

1. **Field Status** shows agent state and puts requests for your attention first.
2. **Memory & Disk** shows RAM pressure, swap use, memory consumers and their
   growth, and free space on the system disk and on Aigora Work when mounted.
3. **Plan Usage** shows the usage limits for your plans.

The list shows the five largest consumers by resident memory (RSS). Agent
rows show the workspace and tab when available. For runtimes such as Node
and Python, Lantern uses the package or script name and working directory
when it can read them. Each row shows how much its RAM use changed and how
long the comparison covers, up to an hour while the pane runs. If the fastest
grower is outside the top five and grows by at least 32 MiB, it gets its own row.
Shared memory can count in more than one process.
On Linux, the pressure figure is the percentage of time that at least one
task stalled for memory over the last 10 seconds.
Run `lantern-app open` to add the pane to an existing Lantern tab. If that
tab has extra panes, move them to another tab first. Use Up and Down Arrow to
scroll a readout. In Memory & Disk, use Left and Right Arrow to see long names.

To add **Copy terminal ID** to desktop tabs, run
`lantern-app tab-copy enable`. On a supported layout, it copies the layout,
tab bar and menu, adds the item to the copies and switches the desktop to
them. The originals stay intact. `lantern-app open` leaves your selected
layout, tab bar and menus alone.

Right-click a desktop tab and choose **Copy terminal ID**. On macOS,
Command-click copies the ID without switching tabs. Lantern copies the
focused terminal in that tab, or the first terminal if none has focus.
Right-clicks inside the terminal still open the usual menu.

`lantern-app tab-copy status` shows `"enabled": false` on a layout without
the item. Run `enable` again to update an older copy or to add the item to
another layout. `lantern-app tab-copy revert` restores the original layout.
If you have changed layouts, use `lantern-app tab-copy revert --layout NAME`
to choose the layout to restore.

Lantern reads your existing `helper.conf` and spawn
defaults. It keeps the old Lantern chat and all existing agents. New work
uses the app's own spaces and terminals. Existing direct connections to old
Herdr retain their legacy action targets and appear in the readouts.

Each new native agent gets instructions in its launch task or setup brief
to communicate with peers in the workspace. Agents use `hc ls` to find
terminals, `hc get` to check status, `hc read` to read output, and `hc send`
with a terminal ID and message to contact a peer.

`sh bin/lantern-app snapshot` reports native and bridged agent IDs. The
read model adapter is read only. The readouts read the app and `hc` in their
own process: Field Status once per check, and Plan Usage twice, since it
confirms each agent's process on a fresh read. Other tools keep using
`bin/lantern-app-read`. Lantern uses `herdr-app` and `hc` to change
native work. It uses legacy commands only for legacy sessions. Do not stop
the old Herdr server while those sessions are connected.

Claude chat launches add status hooks to their private workdir settings. They report
idle at session start, working for prompts and tools, blocked for permission
requests, and done when a response stops (idle in Kata record mode).
These built-in hooks require a POSIX terminal. They write to the agent's
terminal and do nothing outside Herdr. A done status means the response
stopped; it does not prove task completion. Other helpers keep their own
status reporting. Restart an existing Claude chat to load these hooks.

Desktop readouts currently show local spaces. They omit remote app spaces
and keep local work visible. The legacy plugin keeps its remote support.
Use `LANTERN_CONFIG_DIR` to select another helper configuration directory.
Give each configuration its own private `LANTERN_DESKTOP_STATE_DIR`.
Lantern resolves both paths from the folder where you run the command.
Use the same directories for the configuration commands and `open`.
The checkout must stay available while its desktop sessions run.

Field Status and Plan Usage include the agents whose panes sit in a tab of a
local space. Plan Usage also counts a sub-agent parked outside any tab under
its parent's tab; Field Status doesn't show it.

These tools are part of the legacy plugin workflow and aren't supported for
native desktop sessions: `hsh` (including `hsh morning` and `hsh evening`),
`evening.sh`, `bin/lantern_session.py`, `bin/team_observer.py`, and
`bin/agent_switch.py start`. From desktop chat, use `sh bin/onboard show`,
`sh bin/onboard apply`, or `sh bin/onboard doctor`, using the script from
the Lantern checkout. Desktop onboarding uses `LANTERN_CONFIG_DIR` and
`LANTERN_DESKTOP_STATE_DIR`. It checks for `hc` and `herdr-app`. The legacy
plugin supplies its own config and state paths. Both read spawn defaults
from the shared `helper.conf` by default. Legacy Field Status notes, Keep
pins and team mailbox state stay with the legacy plugin.

### Decisions-only Field Status

In desktop Lantern, set `HELPER_DECISIONS_FOR="Name"` in `helper.conf` to
replace the Field Status pane with the date and time, then a numbered
"Decisions for Name" list. Leave it empty to keep the full view. The pane
picks up a change without a restart. Lantern keeps the list in `decisions.json` in its private
state directory:

```json
{"decisions": [{"id": "fw-policy", "ask": "Approve firewall policy v2.14",
                "from": "SOC 2", "since": "2026-12-16T14:40:00+00:00"}]}
```

Lantern updates it with `field_status.py decision set <id> "<ask>" --from
"<agent or project>"` (`--since` for an older ask, `--first` to list it
first) and `decision clear <id>`. A missing file or an empty list shows
"Nothing needs you". A file the pane can't read says so instead. A decision
with an odd time shows without it, and one without an ask is counted on a
line below the others. `refresh` and the review commands are unchanged.

### Optional Kata integration

Kata is off by default. With the project and runtime empty, Field Status
makes no Kata calls and reviews stay local. Only the desktop uses these
settings. Install the Kata CLI on `PATH` for either mode. On Windows use
`kata.exe` and keep Git Bash’s `sh.exe` and `hc.exe` on `PATH`.

**Before upgrading a shared config**, check the separately installed
Herdr plugin. Lantern 0.21.0 rejects the new desktop keys even when empty.
Upgrade the plugin or use a separate `LANTERN_CONFIG_DIR` for the desktop
before enabling record mode. New configs leave these keys commented out.

#### Track a local project

Replace `acme` with the name of an existing project on a ready local Kata
daemon. Use a dedicated project and separate desktop state on each machine.

```sh
lantern-app kata on --project acme
lantern-app kata status
```

Lantern saves the project name and UID in `HELPER_KATA_PROJECT` and
`HELPER_KATA_PROJECT_UID` and sets `HELPER_KATA_RUNTIME="lantern"`.
If you already use herdr-kata, stop its job first and add
`--replace-monitor` to the on command. Lantern cannot stop that job for you.

Start a new chat after switching. Running `lantern-app open` while the old
chat is live reuses it. Exit the helper first, then run `lantern-app open`.
Check `lantern-app kata status` for the mode, project, CLI version and chat
state. If the project is recreated, verify it and run the on command again.

To disable tracking, run `lantern-app kata off` and start a new chat.
This clears the project and removes the desktop-only assignments from
`helper.conf`. Existing issues and jobs stay in Kata. Pause or delete
recurring tasks separately if you want delivery to stop.

#### Existing herdr-kata monitor

For the external monitor, set only `HELPER_KATA_PROJECT` in `helper.conf`
and leave the runtime empty. Enroll the project in herdr-kata with a
`default_checkout` and a worker that supports `persistent_agent`. Start a
new chat with a helper that reports status to herdr-core. Lantern uses one
job for unfinished work. The worker delivers wakes, forbids overlap and
selects only the latest missed run. Field Status only observes this mode.
A run record alone does not confirm delivery. If the chat dies, reopen it
to adopt the job or pause or delete the job in Kata. Ask the chat to stop
monitoring before turning the setting off.

With a project set in either mode, desktop Field Status checks for enabled
schedules, a project pause and each wake job’s latest run time (ET) and
status every minute. It uses the job list when available. Older versions
of Kata may require a separate read per job. A failed read shows
`unknown: Kata did not answer`. After upgrading, run `lantern-app open`
to give an existing home its config path.

#### Requests and project status in record mode

To see requests addressed to you, run
`lantern-app kata on --project acme --inbox team/me`. Use your exact address.
`team` and `team/me` have separate inboxes. Field Status checks once a minute
and shows up to five requests after local notes under NEEDS YOU. If a read
fails, it shows the age of the last good result. After two minutes without
a good read, it shows `unknown`. Viewing a request never clears it. Ask
Lantern to reply or clear it. Both actions require the chat’s Kata identity
to match the inbox address. Omitting `--inbox` keeps the saved address.
To stop inbox checks, set `HELPER_KATA_INBOX=""` in `helper.conf`.

If a wake is missing, run `lantern-app kata doctor`. It checks project
reads, schedule permissions, the Field Status watcher, chat readiness and
runs waiting for a report. Use `lantern-app kata doctor ab12` to check
ownership, expiry, open children and whether the issue has proof Lantern
can use. Both commands only read. They never claim work or send a wake.

Field Status shows PROJECT even with no agents seated. Every minute it
counts open, ready and blocked issues and those that need you. A `+` means
the count is a lower bound. Up to eight rows show issues that need you
first, then parents, then ready work. Only ready work is sorted by priority.
Lantern asks Kata for the first 16 ready issues by priority. A full page
without a total shows `16+ ready`. With older clients or daemons, Lantern
reads the full ready list and sorts locally. Run `lantern-app kata doctor`
to see which query is in use. When the recent issue list is
partial, Lantern also checks for older issues marked `needs-human` or `stuck`.
If Kata stops answering, PROJECT shows `unknown` and the age of the last
good rows.

The line under an issue says what remains. Work marked stuck counts as
blocked and follows what needs you. Issues waiting on another issue come last.

Lantern claims each issue for two hours before it seats an agent. The chat
renews its claims during monitor passes and reviews. No background process
does, so a closed or busy chat can let one expire. If a claim fails or is
lost, the chat stops that work.
Ask Lantern to “take ab12” to claim an existing open issue. When a request
needs several new assignments, Lantern groups them under a parent labeled
`lantern-parent`. Only the child assignments get agents. A row
showing `3/5` means three of its five children are closed. Lantern closes
the parent when all are done.

After a restart, run `lantern-app kata recover` to list open assignments with
their claims, what remains, pull requests and the next step for each. It only
reads, and shows up to 20. To resume an unclaimed one, ask Lantern to take
that ref after checking the previous agent has stopped. Nothing resumes by
itself. Two chats can share an actor name. Leave live claims alone, even
under your own name. The original chat can release its own claim with
`kata --project=acme unassign <ref> --expect-owner <name>` after stopping
its agent and checking ownership. When in doubt, wait for expiry.
Automatic pickup waits for
[kenn-io/kata#2638](https://github.com/kenn-io/kata/issues/2638).

#### Wakes and recurring tasks in record mode

Wakes require local execution in `all` mode on an unpaused project.
Replicas cannot deliver wakes.

The original helper must be in the foreground and report `idle` to Herdr
between turns. Lantern installs a
Stop hook for Claude Code on macOS and Linux in Kata record mode.
Native Windows Claude and other helpers need their own integration to
report `idle`. Wakes stay blocked without that report.
A `done` status cannot trigger a wake.

For unfinished recurring work the chat creates one every-minute job. Field Status
records the run in Kata before typing a fixed wake into its own idle,
reporting chat. It skips busy and missed minutes. Closing Field Status
pauses wakes until `lantern-app open`. Disable the job in Kata to stop
future wakes. A pass still awaiting its report after 15 minutes is marked
failed on the next check and appears under IMPORTANT. An uncertain send
is never retried. SCHEDULES shows the next check in ET or a reason it
cannot run.

You can also ask for a one-time check or a cron schedule, such as checking
open PRs every weekday at 9 in New York. Give an explicit time zone.
Lantern keeps your request locally and checks the disabled job against
the definition you approved. Changes to the time or prompt need fresh
confirmation. After resume, SCHEDULES shows the next clock time in the
job’s zone. Jobs due together take turns as the chat reports back.
Anything still waiting at minute end is skipped.
Use a dedicated project without another adapter such as herdr-kata.

The monitor, cron and one-time wakes require `kata cron job next` (tested
with Kata 0.28.0 and a local `cron_v1` daemon). Kata handles calendar
and daylight-saving rules. Field Status caches up to 60 cron times for at
most an hour. It keeps the fixed time of a one-time job and rechecks each
job’s definition event and discard cutoff on every poll. An unavailable or mismatched preview blocks that wake.
Kata 0.28.0 cannot preview adapter intervals. For elapsed timers of at
least 60 seconds, Lantern counts from job creation and skips missed ticks.

“Wake my chat to check open PRs” needs an idle chat. “Create a task under
ab12 to review open PRs every weekday at 9 in New York” works even with
Lantern closed. Keep the parent open and the Kata daemon running. Each
child inherits the parent’s current owner. After downtime Kata creates
only the latest missed task. Pause or delete the job in Kata to stop it.

When Kata provides delivery details, SCHEDULES labels these jobs `Kata`
and shows the state, next due time (ET), pending count and newest child’s
full issue ID. A `+` means there may be more pending. You can see these
details even with only `HELPER_KATA_PROJECT` set.

#### Completing tracked work

In Kata record mode, the chat finds or creates a Kata issue per
assignment. Desktop Field Status shows its short ID beside stopped
work. Kata receives the title, work key, repo name, goal, steps, PR link,
remaining work and close evidence.
Notes, pins, local IDs and tokens stay local. The chat disables close
transcripts. Before recording Complete the chat closes the issue with a
commit, merged PR or test command and uses the same evidence locally.
Lantern checks the labeled issue with `kata show` for a done close in the
same project newer than registration and any previously accepted close,
even on another pane. Registration binds the project and issue UIDs.
Registration checks for an open issue with a live timed claim under the
current Kata actor. A local work key cannot register an assignment. After
upgrading, restart the chat, then claim and register any unbound assignments
again before closing them.
The commit SHA, PR URL or test command must exactly match one of the
evidence items Kata recorded for that close. Register a new issue for
follow-up work.
If either step fails, the chat posts an IMPORTANT note and the row stays
in VERIFICATION PENDING or keeps its prior NOT COMPLETE result. Other
outcomes leave the issue open.

## Install the plugin

One command after Herdr is installed (installs the plugin and opens it):

```bash
herdr plugin install aigorahub/herdr-lantern && herdr plugin action invoke aigora.lantern.open
```

Or run `install.sh` from a checkout. The first lantern chat asks what to
open when you just name a repo (harness, model, setting). After that,
"open battle-paddle" uses that default.

If you already have a coding agent open, paste the block at the top of
[the guide](https://aigorahub.github.io/herdr-lantern/).

From the marketplace / GitHub:

```bash
# If you previously used `herdr plugin link` for this repo, unlink first.
herdr plugin unlink aigora.lantern
herdr plugin install aigorahub/herdr-lantern
```

Local checkout while developing:

```bash
herdr plugin link /path/to/herdr-lantern
```

Do not run link and GitHub install at the same time for the same plugin id.

### Updates

At light-up the lantern checks whether a newer version is published and, if
one is, offers the update. It asks first and never upgrades itself silently.
There is no `herdr plugin update`; a GitHub install refreshes by running the
install command above again, and from inside the chat that goes through the
same mutate gate as everything else. A linked checkout is never reinstalled
over — the lantern says the checkout is behind and leaves the `git pull` to
you. After an update, quit the chat and reopen the lantern. Reopening restarts
readouts that still run the old code. The note under
[Open it](#open-it) about a leftover tab applies. The check is one
background fetch of the published manifest with a few seconds' budget, so it
never delays the light-up; offline, or before the fetch lands, the lantern
says nothing about updates.

## Pick your helper CLI

The lantern chat runs **one** CLI. That is independent of the spawn
default (`HELPER_SPAWN_KIND`, `HELPER_SPAWN_MODEL`, `HELPER_SPAWN_EFFORT`),
which is what Lantern opens when you name a repo and no harness, model, or
setting.

Leave `HELPER_AGENT` empty to use the first of `agent`, `devin`, `claude`, `codex`,
`grok`, `pi` on `PATH`. Launch prepends `~/.local/bin`, `~/bin`, and Homebrew.

| Helper you want | Install that CLI | `helper.conf` |
| --- | --- | --- |
| Cursor Ultra | Cursor CLI on `PATH` as `agent` (also `cursor-agent`) | `HELPER_AGENT="agent"` · `HELPER_MODEL="grok-4.7-high-fast"` (empty also defaults to that) · `HELPER_PERMISSION="smart"` (`--auto-review`) |
| Devin | [Devin CLI](https://docs.devin.ai) — typically `~/.local/bin/devin` | `HELPER_AGENT="devin"` · leave `HELPER_MODEL` empty (Free rejects `--model`; Devin uses `~/.config/devin/config.json`) · `HELPER_PERMISSION="smart"` |
| Claude Code | [Claude Code](https://code.claude.com/docs) on `PATH` as `claude` | `HELPER_AGENT="claude"` · optional `HELPER_MODEL` · optional `HELPER_EFFORT` (`--effort`) |
| Codex | [Codex CLI](https://github.com/openai/codex) on `PATH` as `codex` | `HELPER_AGENT="codex"` · optional `HELPER_MODEL` · optional `HELPER_EFFORT` (`model_reasoning_effort`) |
| Grok | Grok CLI on `PATH` as `grok` (often `~/.grok/bin`) | `HELPER_AGENT="grok"` · optional `HELPER_MODEL` · optional `HELPER_EFFORT` (`--reasoning-effort`) |
| Pi | Pi CLI on `PATH` as `pi` (typically `~/.local/bin/pi`) | `HELPER_AGENT="pi"` · optional `HELPER_PROVIDER` (`--provider`) · optional `HELPER_MODEL` (`--model`; supports `provider/id`) · optional `HELPER_EFFORT` (`--thinking`) |

To run the Lantern coordinator on GPT-6.3 Astra at medium effort, set
these three lines in `helper.conf` for desktop or the legacy plugin.
Use the exact model ID available to your Codex account.

```sh
HELPER_AGENT="codex"
HELPER_MODEL="gpt-6.3-astra"
HELPER_EFFORT="medium"
```

Leave `HELPER_SPAWN_*` alone to keep your worker defaults. Exit the current
helper and reopen Lantern to switch coordinators. Desktop reuses a live chat.
Lantern launches the Codex coordinator with approvals and sandboxing disabled.

The legacy plugin sets Codex `project_doc_max_bytes` to the size of the
generated `AGENTS.md` plus 1 MiB for inherited project instructions, and it
does not scan parent files. This value overrides any limit set in your Codex
configuration. If the inherited instructions are larger than 1 MiB, Codex can
truncate Lantern's instructions. To allow more, set a larger total in bytes,
for example `HELPER_EXTRA_ARGS="--config project_doc_max_bytes=2097152"`.

Each person on the team sets their own file. Nobody shares one model string.

```bash
$EDITOR "$(herdr plugin config-dir aigora.lantern)/helper.conf"
```

```sh
HELPER_AGENT="agent"
HELPER_MODEL="grok-4.7-high-fast"
HELPER_PROVIDER=""
HELPER_EFFORT=""
HELPER_CWD="~"
HELPER_SPAWN_KIND="claude"
HELPER_SPAWN_MODEL=""
HELPER_SPAWN_EFFORT=""
HELPER_PERMISSION="smart"
HELPER_EXTRA_ARGS=""
HELPER_KATA_PROJECT=""
# HELPER_KATA_RUNTIME=""
# HELPER_KATA_INBOX=""
```

`launch.sh` reads one `KEY=value` per line. Start a comment with `#` in the
first column on its own line. See [helper.conf.example](helper.conf.example)
for the options. Lantern never runs the file as shell code.

The helper prompt is copied once to `prompt.md` in the same config directory
and is never overwritten. After upgrading the plugin, copy the new
`prompt.md` from the repo over that file if you want the latest rules. Devin
also gets the same text as `.windsurf/rules/lantern.md` in the plugin
state workdir. Cursor `agent` gets `.cursor/rules/lantern.mdc`. Claude
Code gets `CLAUDE.md`.

On light-up it snapshots the field (`bin/goals-floor`): pane titles, Claude
`/goal` / recap lines, and who is waiting on you. Ask “what are they
working toward?” for that readout. Ask “Field Status” or “what’s going on”
to restore the Field Status pane. The legacy plugin opens three panes in one tab. Chat fills the left side. Field Status
fills the top two thirds of the right column. Plan Usage fills the bottom third. Focus stays on chat. The repo-backed
`bin/field_status.py` reads Herdr tabs, agents, and workspaces and shows ET
date/time, separate red Important and purple Needs You sections, and every
open tab. Human-readable workspace names are yellow; In Motion, Done, and
Keep are yellow, green, and blue section headers. Keep shows Lantern Home and
only other sessions explicitly pinned by the user; hiding a quiet tab does not
close it. Done agents show a verified short outcome, and verified settled
sessions disappear immediately after closure. Lantern Home is never closed
by this view. The watcher redraws when field state or
notes change and leaves command transcripts out of the chat. Both readouts
stay within the pane. Use Up/Down or Page Up/Page Down to scroll. Press q
to close a readout. A later Lantern open restores it. In the desktop app, an
agent that stopped with an error waits in Verification Pending like a
blocked one, and can't be marked complete. A pane whose program ended
doesn't count as an agent until it is closed.

Lantern keeps Field Status rows and notes in `$LANTERN_HERD_STATE_DIR`, outside
the repo. The runtime prompt calls the detected Python 3 command with
`$LANTERN_FIELD_STATUS pane` to open or reuse the view. For a plain snapshot,
use `python bin/field_status.py --state-dir <private-state-dir> --plain refresh`.
Monitor events can set or clear notes with `note needs-you set|clear <id>` and
`note important set|clear <id>`. A Needs You note must name the exact action
for the user; noteworthy status or review gates with no user action belong
under Important. Legacy review-gate notes display under Important until cleared.
Use `note keep set|clear <pane-or-tab-id>` only for an explicitly requested
Keep entry. A stopped agent appears under Verification Pending. Only a recorded
review with evidence can move it to Done. An incomplete, blocked, cancelled, or
superseded outcome appears under Not Complete. Old `note done` text cannot accept
work.
Field Status displays a “Machine busy” line under the heading without closing
anything when the one-minute load per core exceeds `LANTERN_LOAD_WARN` (default
2) or the number of open finished agents reaches `LANTERN_DONE_WARN` (default 20).
Set either variable to `0` to turn off its check.

On platforms with a load average (Windows has none), set
`LANTERN_LAUNCH_GUARD=warn` to have `herdr agent start` through Lantern's wrapper
warn once on stderr when the one-minute load exceeds `LANTERN_LOAD_WARN` times
the CPU count. The guard is off by default, checks only local load, and gives
up after a few seconds with the launch's output and exit code unchanged.

**Queue builds, tests and linters.** To limit heavy commands for one user
account, in all its workspaces, create
`~/.config/herdr/plugins/config/aigora.lantern/limits.json`:

```json
{"slots": 4, "cpu_percent": 50}
```

Then run `lantern-app run -- go test ./...`. With these numbers, up to four
commands run at once. The first in line starts when a slot is free and the
whole machine's CPU use is below 50%. The first reading takes about two seconds.
Waiting commands say why on stderr. Edit the file to change the limits, or
delete it to turn them off. Running commands keep going.

Only commands started this way count. Start a new desktop chat so it tells
agents to use the queue. On Linux, run `lantern-app run` outside sandboxes
with their own process list, such as Codex's or Claude Code's. Other
sandboxes need write access to
`~/.local/state/herdr/plugins/aigora.lantern/limit/`. For other agents,
including legacy plugin chats, paste this line into `AGENTS.md` with the
full path to your launcher:

> Run builds, tests and linters as `lantern-app run -- <command>` with a long timeout because they may wait. Do not use it for servers or watchers.

**Limit agent starts.** Lantern can make new agents on this machine wait while
too many are working or the CPU is busy. To turn this on, add `agents` to the
same `limits.json`. `cpu_percent` is required and `slots` is optional:

```json
{"agents": 20, "cpu_percent": 50}
```

Then start a new chat in the desktop app or legacy plugin. The desktop chat
starts and resumes agents with `lantern-app start -- <command>`. Each tab
opens at once, but its agent waits until fewer than 20 agents are working or
starting and CPU use is below 50%.
The tab and Field Status say why. Close the tab to cancel.

In the legacy plugin, `herdr agent start` counts the chat making the request,
so set `agents` to at least 2. If every working agent is waiting on a legacy
start, stop one of them to free a place.

To turn the limit off, remove `agents`, or delete the file if it has no
`slots`. Waiting agents then start.

Idle agents do not count. Each start holds a place for 60 seconds, even if it
fails. An agent that takes longer to report working doesn't count until it
does, so another can start in the meantime. Legacy agents count on the
server making the start; others may not, even those in the app.
A provider switch waits before it opens its tab, and its replacement may
count twice for up to 60 seconds.

These do not wait:

- desktop starts without `lantern-app start --`
- work sent to open agents
- remote starts and automatic restores
- starts by agents that the legacy chat opened, which call Herdr directly
- headless Codex jobs, which do not count either

On Windows, usage and `reap` cannot identify agents started with
`lantern-app start --`.

Register each new assignment with `field-status task <pane-id> <task-id>`. Run
`field-status pending` to get JSON with the current task and token. Inspect the
output and record the review:

```sh
field-status outcome <pane-id> --task <task-id> --token <token> \
  --status complete --evidence 'commit and check results' --summary 'Verified result'
```

Use `incomplete`, `blocked`, `cancelled`, or `superseded` for other outcomes.
Both `pending` and `refresh` return exit code 3 while reviews remain pending.
`watch` continues to run. Each token binds the task generation, session, terminal,
pane, tab, provider sequence, and observed work cycle. A new assignment, turn,
or replacement session invalidates the old review. Herdr versions without
`completion_seq` use `state_change_seq`. Native terminals use their terminal ID
and status timestamp. Sources with no sequence or session/terminal identity can
still display status, but cannot receive an accepted outcome. Lantern keeps the
Herdr 0.7.5 minimum.

Plan Usage includes plans with an open agent tab anywhere on this Herdr
server. Idle and Done tabs count. Tabs hidden from Field Status still count.
The configured Fugu plan also stays visible after a short review command ends.
Local `usage-preferences.json` in the server's shared usage directory can hide services
with `excluded_providers` and keep Claude, Google, and Grok visible without an
agent with `pinned_providers`. For example, use
`{"excluded_providers":["fugu"],"pinned_providers":["claude","agy","grok"]}`.
Lantern checks the local profile before it applies exclusions. A Codex
process can use Fugu. Lantern sends no usage request to an excluded service. Pinned rows use the local saved logins and
the same quota readers as open agents. They do not start agents.
The table shows one row per service, including Claude, OpenAI, Grok, Google,
Fugu, and other open services. A configured TeamClaude proxy adds two pool
rows. See [TeamClaude proxy quota](#teamclaude-proxy-quota).
Its columns are Service, Session left, Week left, and Week resets.
Allowances use percentages. Weekly resets use local time,
such as Sun 05:00 EDT, for the limit that sets the displayed weekly percentage.
The native Claude row shows all-models limits in the table and lists separate
model-specific weekly quotas below. Other tied limits with different reset times show Varies. Missing or expired reset
times show --. Panes under 39 columns retain the percentages and ask for more
width to show resets. It omits IDs, model names, plan codes, credit balances,
source details, and tab counts.
When a service has saved usage resets, two more columns appear: Resets (how
many) and Expires (the local date the oldest one expires). Codex reports its
reset credits in the usage read Lantern already makes. Services that don't
report resets show --, and a service with none shows 0. Expires shows -- when
Codex doesn't list every reset, a date can't be read or has passed, or another
login of that service hasn't reported resets, even one still being read, so
the oldest is never guessed, and No expiry when they don't expire. Panes under
69 columns keep the table as it is and add one line, such as "OpenAI: 2
resets. The oldest expires Oct 22." Plan Usage only reads the balance.
Only a registered team lead can spend a saved reset under the team policy.
Each period shows its lowest remaining percentage across that service's
limits and login profiles. It never adds percentages. This is a conservative
service summary. Percentage columns align to the right. Low allowances use
color. A warning marks stale values, failed updates, or a required sign-in.
Unreadable extra tabs do not add warnings when that service has measured
limits. A service with no measured limits still shows its state.
NO_COLOR disables color. Plain snapshots have no color.

The watcher scans tabs every five seconds and reads usage every 60 seconds.
All usage panes share one collector. A changed login hides prior values.
Ordinary read failures keep the last measured value with a warning. When
Herdr is slow or unavailable after a verified scan, the table stays, marked
out of date; before the first verified scan, the pane shows the error.
Values become stale after 120 seconds. Missing values show --.

Antigravity reads `agy -p /usage --output-format json`. It extracts the
remaining fractions from the Gemini quota group and requires zero
model turns. Disabled buckets and the separate Claude/GPT quota group do
not affect the Google row. The reader uses the open tab's HOME and checks
the local login file before and after the read. On macOS, it also checks
the current OS user's Keychain login when HOME matches that user's home.
It stores only a credential digest, never the credential. It does not
invent a billing account ID from the installation ID.
Grok reads the saved OAuth subscription with cookies off. An inherited API
key or base URL does not block that plan reading. Those values never enter
the quota probe. A custom OAuth token remains unsupported.
Fugu reads Sakana's `/v1/usage` API. Open Codex profiles use their selected key.
The local `fugu` profile also supplies limits when no Fugu agent tab is open.
It uses Lantern's HOME and CODEX_HOME. Both modern profile files and legacy
profiles work. The local reader uses the configured key from its environment
or the private `CODEX_HOME/.env` store. It never runs the store as shell code.
Changed keys or profile files hide prior values. The reader converts used
percentages to percentages left and shows the weekly reset in local time.
It makes no model calls. The API key never enters the shared cache.

### VibePulse spend and limits

On macOS, Plan Usage can also show today's estimated spend per agent and limits
for services Lantern doesn't read itself, both from
[VibePulse](https://github.com/kenn-io/vibepulse). This is off by default. It
needs a VibePulse build that includes the `vibepulse-export` helper, and that
build must have refreshed at least once.

Add the helper's absolute path to `usage-preferences.json`, next to any
settings already there:

```json
{"vibepulse_export": "/absolute/path/to/vibepulse-export"}
```

The path, after following symlinks, must be an executable file named exactly
`vibepulse-export`. Lantern shows a note and runs nothing otherwise, so a path
to the VibePulse app never opens it. Remove the setting to turn this off.

- **Estimated spend** is what today's tokens would cost at per-token prices, not
  what a subscription billed. Each agent has one line however many tabs it has,
  covering all accounts and machines in VibePulse's source. The heading says
  whether that source is `local` or `server`. The line below gives the day,
  time zone, read time, and whether automated sessions count. `Unknown` means
  some usage has no known price or couldn't be read. `USD 0.00` is a real zero.
- **VibePulse limits** shows the percentage left. Lantern skips the services it
  reads itself and those in `excluded_providers`. Exclusions don't hide spend.

Lantern reads the helper every 60 seconds, even with no agent tabs open. The
helper prints VibePulse's last results and never contacts a provider. An
asterisk marks a value older than twice VibePulse's refresh interval, or one
VibePulse couldn't refresh. Amounts disappear when their day ends, and a
percentage disappears once its reset time passes. If the time zone changes, the
helper refuses the old spend until VibePulse refreshes. Spend and limits fail
separately: a failure adds a `VibePulse:` note, keeps that part's last good
value, and leaves the other rows alone.

### TeamClaude proxy quota

For a remote TeamClaude server (including an Umbrel install), opt in by setting
`LANTERN_TEAMCLAUDE_URL=https://proxy.example.com` and
`LANTERN_TEAMCLAUDE_API_KEY` in the environment that starts Lantern's usage
watcher. In the desktop app the pane inherits the Herdr core's environment,
not necessarily the shell running `lantern-app open`; configure the environment
where that watcher actually runs. Use the proxy's control API key, not an
upstream Anthropic token.
Keep it out of command arguments and tracked configuration. Restart an existing
watcher after changing its environment.

Plan Usage adds **TC pool** and **TC Codex** alongside the native rows.
Native Claude still uses the usual reader when open or pinned. Native OpenAI
still shows saved reset credits from supported Codex logins.
Lantern reads both pool endpoints every 60 seconds after a successful read,
even when no agent tabs are open.

- **TC pool** reads `GET /teamclaude/quota` and weights enabled Claude
  subscription accounts by tier when they have a known tier and a reading for
  that window.
- **TC Codex** reads `GET /teamclaude/status` and averages enabled Codex
  subscription accounts equally among those with a reading for that window.

Disabled accounts, API keys, and third-party backends are excluded. The pool
rows show session and weekly percentages. A window with no reading and the
weekly reset column both show `--`. Exclude `teamclaude` to hide both pool
rows. Excluding `claude` hides native Claude and `TC pool`. Excluding
`codex` hides OpenAI and `TC Codex`.

A Codex seat counts toward `TC Codex` when its effective model provider's
`base_url` uses the pool's scheme, host, and port with the path
`/backend-api/codex`, optionally followed by a slash. Lantern checks
`config.toml`, the selected profile, and overrides such as
`-c model_provider=<name>`, `--config model_provider=<name>`, or
`--config=model_provider=<name>`. Overrides outside the supported settings
prevent binding. Lantern checks config file and symlink timestamps against
the Codex process start. A config change after launch or an unknown start time
leaves the seat unbound. Restart Codex after editing its route.
Binding requires Python 3.11 or later and checks local settings only. Codex managed
requirements can override the local route. Unbound seats keep their usual
OpenAI readings or notices. The row reports total pool quota regardless of
which account serves a bound seat. Claude seats, Codex commands that reopen
or fork saved threads, Codex seats using a remote app server, and seats
connected only through `HTTPS_PROXY` have no pool binding.

Set the URL to an HTTPS origin using an ASCII hostname, including punycode,
or a bracketed IPv6 literal. Use plain HTTP for loopback proxies only. Reads
verify TLS, ignore inherited forward-proxy settings, refuse redirects, limit
response size, and stop after ten seconds. Pool reads require no upstream
probe or model request.
Reads trust Python's default CA bundle. For a private CA, such as a
self-signed Umbrel certificate, set `SSL_CERT_FILE` (a bundle) or
`SSL_CERT_DIR` in the watcher's environment. Each replaces its default
location, so include public roots too.
The private snapshot stores normalized quota and a hashed binding. A change
to the origin or API key drops the old binding. The pool footer names the
source and shows configuration and read errors. HTTP 401 and 403 clear the
affected row's cached reading and report denial. Other read failures keep
the previous value, mark it stale, and report the failed refresh alongside
`* stale` in the footer.

An asterisk marks a reading when two minutes have passed since Lantern read
TeamClaude, a refresh or Herdr scan fails, or the earliest known reset among
accounts included in that window is due. See
[TeamClaude's quota contract](https://github.com/KarpelesLab/teamclaude/blob/master/docs/quota.md).

Native Codex, Claude, Antigravity, and open Fugu tabs require a readable
process environment. On Windows, Lantern reads it only from 64-bit agents that
run as the same user. It finds each agent's home the way the agent does: Codex
from the Windows profile folder, Claude from `USERPROFILE`. Claude's reset
time there needs Python's `tzdata` package. If it is missing, the Week
resets column says `Reset time needs the tzdata Python package`. The configured
Fugu profile read does not require a process environment.
A pinned npm `claude.cmd` in a folder whose path has `&`, `^`, `%`, or `!` is
refused with a message: npm's own launcher can't run there.
Grok on Windows says that CodexBar has no Windows build.
Unsupported agent kinds show Limits unavailable. API credentials and custom
provider settings can prevent Codex or Claude subscription readings.

Codex uses its native app server and Claude its own `/usage`. Grok requires
CodexBar CLI 0.74.0. The first time a Grok row needs it, Plan Usage installs
the pinned CLI into private Lantern state, once per run, the same way
`sh bin/plan-usage install` does. The installer checks the release digest.
It uses the system's CA certificates when Python ships without any.
It does not install the desktop app or change the user's CodexBar config.
If the install fails, the row says to ask Lantern to install it, and
`sh bin/plan-usage install` shows the error. There is no Windows release
asset for this dependency. An absent dependency affects only its provider row.
An absolute `LANTERN_CODEXBAR_BIN` can select a CLI of the same version, and
then nothing is installed. An invalid explicit path does not fall back to
another tool, and the row says so.

Claude's updater deletes old versions while tabs still run them. A Claude
tab keeps its reading: Lantern uses the version that `~/.local/bin/claude`
starts now, and only from the same `claude/versions` folder. Lantern's own
chat tab, which runs Claude in place of a shell, counts like any other tab.

Use the detected Python 3 command with `$LANTERN_PLAN_USAGE pane` to restore
the usage pane. It replaces a watcher still running code from before an
update. `refresh` prints the shared cache. `collect` makes one bounded
collection when no watcher owns the collector. State stays outside the repo.
The readout does not send prompts or start model turns.

Lantern works great with Elves. Without Elves it is still the Herdr
plugin: workspaces, panes, agents. If `.elves-session.json` files exist,
it also snapshots those runs (`bin/elves-floor`). Ask “how’s the night
shift?” It does not cobble or land.

Mutating `herdr` commands (create, start, focus, close, …) go through
`bin/herdr`, which reruns them with `HERDR_HELPER_OK=1`. Ask for
something and the lantern does it, then tells you what it did. It stops
to ask only when the ask itself is unclear: no target named ("clean
up"), or a name that matches two repositories. Closing, killing, and
removing are not exceptions. It never closes the lantern's own tab.

Agents the lantern seats for you start without stopping for ordinary
approvals. `agent start` passes each kind's own flags after `--`: Claude
Code and Grok get `--permission-mode auto`, Cursor `agent` gets
`--auto-review --trust`, Codex gets
`--dangerously-bypass-approvals-and-sandbox` so a Codex tab does not wait
for command or sandbox confirms. The herdr wrapper puts that Codex flag
immediately after `--`, including when the seat omitted it or placed it
after resume or review. Kinds without a listed tier get no extra flags.
A saved team seat can select yolo with `permissions`. For a direct yolo
request, Lantern waits until the user
confirms the exact flag and the protections it removes.
Pi has no permission modes: `HELPER_PERMISSION` is accepted and ignored for
Pi, and Lantern never passes any approval-bypass flag to it.

Lantern can clear startup screens on a seat it just opened. Examples
include trust for that exact workspace, a new chat confirmation, and a
welcome screen. It reads the exact pane before each key and checks the
result. On both paths, readiness requires a fresh read of the exact pane
that shows the usable harness input prompt with no active dialog. The
manager grants routine tool, command, file, and network permissions
needed to start the seat in its configured state in that workspace.
It reports blocks that need a decision, such as login, account choice,
quota, payment, or requests outside that scope. Cutoff recovery for an
existing run keeps its separate login restart procedure.

Seat language selects the CLI and model separately. "Cursor" uses `--kind
cursor` with Sol high Fast when the live catalog lists it, otherwise the
first high and fast entry that is not `auto`, Composer, or Grok. If none
remains, Lantern refuses the request. Bare "Grok", "Grok Build", and
"SuperGrok" use `--kind grok`. The Grok default is `grok-4.7-build-fast` at
medium effort. "In Cursor with Grok" uses `--kind cursor`. "Fugu" uses
`--kind codex` with the `codex-fugu` profile (`-p fugu`) and a model from
the installed `fugu.json`. The default is regular `fugu` at high effort.
Fugu Max, Ultra, and effort max are selected only when the user names them.
Lantern checks the selected model with `bin/model-preflight` before it
seats anything. It stops on a failed catalog check or a model it knows
will not work, and names one live substitute. Do not seat on a guess
when the catalog check fails. A usage line with no reset
time is still valid. Missing quota info on a harness that has no usage
command is not a failed check.
Claude token logins can return costs without quota buckets. Preflight checks
the model and effort, then reports `quota: unknown`. It does not claim
remaining quota. A usage timeout or failed usage read also reports
`quota: unknown` and seating continues. An explicitly logged-out Claude
account still fails. A parsed bucket at 100%, or a line that says the
limit was hit, still makes that model unavailable.

"There is a PR on battle-paddle, get a Codex review" is a review route.
Lantern resolves the repository and pull request with Git and `gh`. It checks
the model before it creates a workspace or tab. It reuses a matching Codex,
Cursor, Cursor Grok, or Grok Build agent. Otherwise it seats the requested
kind with its real review or read-only plan command. Lantern never checks out
the pull request or edits the product repository.

GitHub repositories Lantern creates are private. `gh repo create` always
includes `--private`. It does not pass `--public` unless you explicitly ask
for a public repo.

After a seat the lantern renames the agent's tab to
`<slug> · <kind>` and says in one line what is running where: the slug, the
kind, the live model, effort, fast state, and the task the agent was given, or
that it has the workspace brief and no task yet.

Every fresh seat gets one opening prompt. The prompt tells the agent to load
the herdr skill, how to prompt the other agents in that workspace, and to put
more work in a new tab instead of splitting its own tab. The herdr skill
defaults to a sibling pane. This prompt overrides that default. A resume does
not send the prompt again.

## Temporary Codex jobs and cleanup

Lantern keeps full interactive Herdr agents as the default. They are the right
route when work needs repeated steering, resume, team coordination, or a
durable live session.

When you explicitly call a bounded Codex task temporary, disposable,
low-importance, or one-shot, Lantern can use
`bin/codex-headless` instead. Read-only research runs in `research` mode;
bounded edits run in `update` mode. Both use `codex exec --ephemeral`, so the
job does not persist a normal Codex desktop session. The launcher performs the
live Codex model route and preflight, passes the task on stdin, and saves the
final response privately under Lantern state outside the product checkout.
It does not create a Herdr workspace, tab, or agent for the job.

The headless route deliberately has no resume, fork, arbitrary native-flag,
or dangerous-bypass surface. Research is read-only. Updates use Codex's
workspace-write automatic review mode. Codex login is inherited in place;
Lantern does not copy, serialize, or print authentication/config material. A
successful update still requires inspection of the real diff and the repo's
required tests. If a one-shot job needs steering, move the work to a fresh
interactive agent—an ephemeral job cannot be resumed.

For example, on Windows:

```powershell
bin\codex-headless.cmd research --cwd C:\work\notes --job state-2026-09-15 "Read the durable context and report today's state. Do not edit or send external messages."
```

`--cwd` is required. `--model` takes a spoken Codex model phrase and is
optional; without it the job uses the live Codex default. `research` cannot
edit. Use `update` only for an explicitly authorized bounded edit. Every
instruction needs a unique job slug and starts a fresh `codex exec
--ephemeral` run; there is no session to resume and no normal Codex
desktop/web history entry.

A running job reserves its name. If the launcher stops, inspect the
`headless/.<job>.running` record in private state. Check that the original
writer has exited. Preserve any output at the recorded path and check the
worktree for completed edits. Clear only that job's running record after
these checks. Use a new name for new work. A publication failure reports
the retained output path. Final and partial files are never replaced.

Ask `clean completed sessions in <repo or workspace>` to clean a named scope.
Lantern closes only settled tabs whose edit results are committed with a clean
checkout, or whose non-edit findings are durably saved; whose required task,
repository, dependency, and integration checks pass; and which have no active
task, handoff, child, monitor, or downstream consumer depending on the live
session. It rechecks identity and repository state immediately before close
and reports failed gates without closing those tabs. Workspace cleanup requires
every child tab to pass. Worktree removal remains separate. The Lantern home
tab, pane, and workspace are never cleanup targets. `close bar` remains the
stricter merged-branch-and-deploy workflow.

At the end of the day, run this from a terminal outside the Lantern pane:

```powershell
hsh evening
```

`hsh nightly` is an alias. Lantern dependency-audits the field, preserves all
active, unresolved, ambiguous, or depended-on workspaces, and closes only
completed workspaces explicitly marked temporary that pass every cleanup
gate. It then atomically writes a compact private handoff with durable results,
pending dependencies, failed gates, and morning actions. The outer action
verifies a new handoff ID before it closes the Lantern home pane. For a Codex
Lantern, launch also stores only `CODEX_SESSION_ID` and the exact pane/workspace
IDs in private plugin state. Evening captures the exact Codex PID, closes that
pane, proves both pane and process exited, and only then calls the supported
`codex delete <UUID> --force`. That removes the old Lantern chat and its
associated child-agent records from normal Codex desktop history. It never
deletes the running session and never edits Codex history files directly.

If the identity receipt is missing/mismatched, process exit cannot be proved,
the installed Codex lacks exact deletion, or deletion fails, evening exits
nonzero, plainly reports that history cleanup is incomplete, and leaves the
saved session in place. Handoff failure still leaves Lantern home open. Herdr's
server and preserved work are never stopped, so you can close the Herdr window
normally after successful cleanup.

In the morning, run:

```powershell
hsh morning
```

That opens a fresh Lantern session, loads the handoff, reconciles it against
the live field, and attaches Herdr when run outside it. Windows users can put
the included `hsh.cmd` on `PATH` and use `bin\codex-headless.cmd`; Git Bash
users can use `hsh` and `bin/codex-headless` directly.

How to use it (GitHub Pages, after this lands on `main`):
[aigorahub.github.io/herdr-lantern](https://aigorahub.github.io/herdr-lantern/).
Team setup notes: [howto.html](howto.html). Changelog: [CHANGELOG.md](CHANGELOG.md).

## Ship work across repos

Name the repos and the result you want. Ask Lantern to choose useful work:

```text
Ship high ROI issue fixes in storefront, billing-api, and admin-console.
Ship performance improvements in storefront and billing-api.
```

Or name the changes:

```text
Ship saved carts in storefront and invoice exports in billing-api.
```

Ship means the full job through clean merge. Agents check relevant issues,
comments, docs, and related PRs before they plan. They use existing issues
when available and check for work already in progress or already fixed.
Broad goals select one bounded batch per repo. Named tasks keep their scope.
Performance work needs a baseline and evidence of improvement. If no useful
work fits the goal, Lantern reports the checked evidence and records that
no change is needed. It does not create a PR for that result.

Lantern states the targets and starts the repos in parallel within available
capacity. Drivers open draft PRs early, handle independent reviews and fixes,
update docs and versions, merge when clean, and check deployment. Lantern
handles routine scoped permissions and asks only when a decision blocks
progress. It reports the PR and result for each repo, including any block.

Lantern keeps the work moving. It tracks each assigned task and its next
step in a persistent list. A recurring monitor checks progress, grants
routine permissions, resumes stopped sessions, and directs idle drivers to
the next gate. It verifies results before marking tasks done and stops the
monitor when all selected work is done. It keeps other repos moving when
one needs your decision. Ask `status` to see progress.

Keep Lantern open during the run. It uses a native recurring job when its
host provides one, or an active check loop otherwise. Reopen Lantern after
a restart to recover unfinished work. If every remaining task needs your
input, Lantern reports the blocks and pauses checks until you answer.

Add `stop before merge` or `PRs only` to keep the work unmerged. That stop
point overrides earlier broader authority. Use saved model preferences or
name a model in the request. There is no required command syntax or run name.

### Put a team on one task

Ask for a lead with helpers, or compare proposals from several models:

```text
Brainstorm ways to simplify onboarding. Have three models compare approaches.
Investigate slow checkout. Give the driver database and frontend helpers.
Ship saved carts in storefront. Use helpers where useful.
Ship high ROI issue fixes in storefront, billing-api, and admin-console. Run two repos at once, with up to two helpers per driver.
Have Claude and Codex propose solutions independently, then compare them.
```

The lead assigns bounded work and combines the results. For brainstorming,
agents prepare separate first proposals. They then critique the proposals
before the lead makes a recommendation. Missing evidence and unresolved
differences remain in the report. Brainstorming and investigation stop with
findings. They do not authorize edits or merge.

Use Elves 2.37.0 or later for team assignments and the callback adapter.
Lantern supports native Windows. Elves team execution on Windows requires
WSL2. The executable, state, and credential paths must be valid inside the
Elves environment; native Windows paths cannot be used unchanged in WSL2.
When you name a saved team, Lantern uses its routes as your explicit choice.
When you name no team, Lantern reuses the Elves routes and substitutes.
Named models and team limits take priority. Without a requested count,
a comparison starts with a lead and two proposers. Helpers cannot expand
the team or change their own scope.

Writers use separate worktrees and assigned paths. The Elves driver owns
dependencies and integration. Contributors can discuss findings, but an
author or substantive design contributor cannot provide the final independent
review. Prefer another model family. A separate qualified agent from the
same family is valid when no other family is available under the saved choices.

Agents send persistent reports through `bin/team-mailbox`. The Elves adapter
consumes reports at safe checkpoints. Messages survive a busy chat or process
exit, but they do not wake an agent automatically. Herdr event observation
provides hints for the existing monitor. It does not prompt chats. Lantern
continues scheduled checks and verifies evidence before it marks work done.

Each local credential binds one actor to its run, tasks, session, model, and
permitted peers. Credentials stay outside repos and logs. A report can request
help; it cannot grant permission, replace a model, or authorize merge.
The transport uses Python's standard library and a private local SQLite store.
Launch exports native callback paths as `LANTERN_TEAM_MAILBOX` and
`LANTERN_TEAM_STATE_DIR` for the Elves adapter. Exact registration retries
preserve credentials after process failure. Retired actors retain access to
inspect their archived messages, but cannot send or consume further work.
Use the [interactive team guide](https://aigorahub.github.io/herdr-lantern/teams.html)
for copyable requests and a request builder.

See the [team rules](herd-workflows.md#teams-on-one-task) and
[callback protocol](plans/team-protocol-v1.md) for setup and recovery.

### Managerial guidance

Lantern gives each team lead the roster, shipped manager rules, and
managerial guidance with your adjustments. Add your adjustments to
`guidance.md` in the Lantern config directory. Lantern reads this optional
file each time it sets up a team,
so a change takes effect without restarting Lantern. The file changes
management defaults only. The shipped manager rules, safety, permissions,
and authority still apply.
Say “remember that as manager guidance” to add a line from chat.

### Saved teams

Save a team in `teams/<name>.json` in the Lantern config directory. Say
“save this as my review team” to save it from chat. Open it by its name
or an alias. Lantern reads the file on demand and checks each exact model
and effort before it seats the team. An unavailable route stops the
affected launch unless it meets the saved usage fallback rule.

```json
{
  "name": "implementation",
  "aliases": ["build team"],
  "startup": "ask",
  "switch_below": 1,
  "agents": [
    {"role": "lead", "harness": "claude", "model": "claude-opus-5-5", "effort": "high"},
    {
      "role": "worker",
      "harness": "codex",
      "model": "gpt-6.2-sol",
      "effort": "high",
      "permissions": "yolo",
      "fallbacks": [
        {"harness": "grok", "model": "grok-4.7-build-fast", "effort": "medium"}
      ]
    },
    {"role": "reviewer", "harness": "agy", "model": "gemini-3.8-flash-high", "effort": "high", "mode": "plan", "permissions": "yolo"}
  ]
}
```

Use a lowercase file name slug with letters, digits, underscores, or
hyphens. Start it with a letter or digit. A seat can also specify
`service_tier` (use `fast` when the route supports it), `mode`, `label`, or
`notes`. Put shared notes in the top-level `coordination` field. Set
`startup` to `ask` to report a visible startup blocker without sending keys.
The default is `auto`. The team receives its roster and the lead receives
the guidance and manager rules. The team waits for a task.

`switch_below` is the percent of weekly or 5-hour usage left, default 1.
A manager can switch a seat when its usage is below that threshold or a
verified usage limit stops it. The manager chooses the first listed
fallback with more than the threshold left in a different provider pool.
A fallback gives an exact harness, model, and effort. It can also set
`service_tier` and `mode`. Unknown usage alone never triggers a switch. With
no qualifying saved fallback, the manager reports and keeps the seat. A
switch starts a new seat at a safe boundary and preserves the old session.

A saved team's lead can spend one Codex usage reset per run by default.
To change the cap, add `"usage_resets": {"max_per_run": 2, "wait_horizon": 20}`
at team level. Use a zero cap to keep resets off. The wait horizon is
in minutes. Lantern home records the roster when it opens the team. The
lead can read the balance with `python3 bin/codex_resets.py status --seat <id>`.
Use the helper from the installed Lantern folder.

For a weekly limit, Lantern waits for a near refill, then checks for a
reset before fallback. For a 5 hour limit alone, it checks the saved
fallbacks first after the wait. Early checks require a clean, pushed
boundary and a reason for the next packet. One slot is reserved for each
attempt that might have spent a credit, including `nothingToReset`.
Set the cap to 2 or more to leave room for a later spent stage.
The helper verifies active native Codex sessions on macOS and Linux.
An improved balance alone does not authorize a restart. Wait for `resume`
for the same idle assignment, session and turn. A blocked model pool still
blocks the seat. For `pending`, recheck the saved attempt. For `unresolved`,
stop spending and retain the ledger for comparison with the provider record.
Its private audit ledger is in the Lantern `resets` directory under
`XDG_STATE_HOME` (default `~/.local/state`).

A seat with `"permissions": "yolo"` authorizes its verified CLI bypass flag.
Without that field, normal permission tiers apply. A fallback inherits the
seat's permission setting and cannot raise it. A saved team grants no
permanent broad access or authority to deploy, publish, or take other
financial action. A lead merges a pull request once its reviewers and
required checks are green.
Managers grant routine permissions within the assigned
task and role. [Shipped manager rules](manager-duty.md)

### Saved workflows

Save working principles in `workflows/<name>.md` in the Lantern config
directory. Say “save this as my focused review workflow” to save from chat.
Use the same file name slug rules as for teams.

```markdown
Name: Focused review
Aliases: Focused
Default team: review

Reviewers read the exact commit before sharing findings.
Findings name the affected behavior and give evidence.
```

The `Aliases:` and `Default team:` lines are optional. Say “set up the focused
review workflow” or “use my focused workflow”. Add “with the review team”
to choose a team explicitly. Lantern uses that team or the default team.
If neither is set, Lantern asks once. The team receives the roster, the
lead receives the guidance, manager rules, and workflow principles, and
the team waits for a task.
A saved name or alias only selects a workflow in an explicit workflow
request. The file grants no authority to start work or land changes.

### Other workflow phrases

Lantern starts and monitors selected work across many repos through clean
merge. Each Elves run has one live driver. That driver owns changes, run
records, independent review, fixes, and authorized merge. Lantern monitors
from its home tab and raises only decisions that need you.

| Say this | Result |
| --- | --- |
| `sweep battle-paddle, image-maker with astra high` | One audit agent per repo. High ROI issues only. Stop before Elves. |
| `issue harvest battle-paddle, image-maker` | Read open issues. Bring a menu of 1-3 landable runs per repo. You pick. |
| `stage relay recovery on battle-paddle with astra high` | Plan PR if needed, implementation draft PR, worktree, and exact phase routes. Stop before execution. |
| `landable loop relay recovery on battle-paddle with astra high, merge when clean` | Audit, stage, execute, independent review, fix, re-review, docs + changelog + version, driver merge, post-merge steps for its landing path, report closable. |
| `parallel pack relay recovery on battle-paddle and export fixes on image-maker with astra high, merge when clean` | Start the selected independent runs. Continue healthy runs when another blocks. |
| `cutoff resume relay recovery` | Exact session, same kind and model, same worktree and phase. No silent substitute. |
| `close bar` | List merged tabs whose merged branch is current, with a passed deploy check or a stated deployment block. You name what to close. |

For `landable loop` and `parallel pack`, omit `merge when clean` to stop at a
landable PR unless you already gave merge authority for that run. A sweep, harvest, or stage never grants merge authority.
Lantern never merges or edits product repositories. It never prompts a working
chat. During cutoff recovery, a login picker gets one exact process
restart with the recorded resume arguments and no input keys.
Lantern and its team leads keep their managed seats moving. They answer
questions within scope, inspect stalls, and advance idle seats with work
left. They grant routine permissions for the accepted Elves run, the
assigned task and role, or the configured startup in the exact workspace.
They read the prompt, choose the narrowest visible option, and verify the
seat resumes. See the [shipped manager rules](manager-duty.md).
Lantern never closes its home tab. See [the herd contract](herd-workflows.md).

Run ownership and phase records come from the installed Elves skill. Prewalk
uses one worker session and one packet. Its supervisor resumes the same session
on the bound execute route. Review uses an independent session. Parallel
batches within a repo belong to that repo's driver and Elves lane checks.

New implementation work gets a draft PR at the first useful push, before
bulk execution. The driver reuses that PR and checks whether the configured
bots review drafts or need a documented request. Lantern tracks the PR and
bot state. The driver reads findings at safe batch boundaries. Bots that
skip drafts remain a recorded block while work continues. Incomplete work
stays in draft. Early bot reviews do not replace final independent review.

`herd-workflows.md` loads on each launch, even with a saved custom prompt.
Reopen Lantern after an upgrade to load it.

## Live model routes

`bin/model-route` reads the installed catalogs and returns separate argv.
`bin/model-preflight` checks the resolved route before a herd change.
Gemini seats use exact IDs and a guarded native thinking bridge, with no default
model or Lantern substitution. Static package evidence is separate from account
access; native CLI remapping remains explicit. See [Gemini routing](docs/gemini-routing.md).

- Codex: `astra`, `gpt-6 astra`, and `astra high` select `gpt-6-astra`.
  The default is live Astra at its catalog effort, currently medium, with
  Fast off. The route sets `service_tier="default"` to override inherited
  priority settings. Efforts are low, medium, high, xhigh, max, ultra, and
  persistent when the catalog advertises it. Lantern’s Astra coordinator uses
  persistent when `HELPER_MODEL` resolves to Astra, `HELPER_EFFORT` is empty,
  the live catalog supports it, and `HELPER_EXTRA_ARGS` does not select a
  model, profile, or reasoning effort. Unrelated Codex config such as
  `service_tier` remains compatible. Set `HELPER_EFFORT` to keep another effort.
  Worker and reviewer defaults stay on the ordinary catalog default. Bare
  `gpt-6` requires a choice. It never silently selects GPT-5.5.
- Claude: `fable high`, `fable 5.1 high`, and `claude-fable-5-1 high`
  resolve to `claude-fable-5-1`. The live initialization response supplies
  the exact model and its effort levels. Fable 5.1 supports low, medium,
  high, xhigh, and max. It keeps the Fable quota check and substitute consent.
- Cursor: `fable 5.1 high` and `fable 5.1 thinking high` select the exact
  `claude-fable-5-1-*` entries. Cursor Astra remains unavailable unless
  `agent --list-models` adds it. The Cursor default is Sol high Fast
  when it is listed, otherwise the first high and fast entry that is not
  `auto`, Composer, or Grok. If none remains, the request is refused.

The 2026-09-05 check differs from the kickoff catalog. Codex now lists Astra
Fast with tier ID `priority`. The default keeps it off. A Fast request needs
one live Fast tier ID. Tests also cover catalogs with no Fast tier. Claude
Code 2.1.257 help still gives `claude-fable-5` as an example. Its live SDK
initialization response lists `claude-fable-5-1[1m]` with
`resolvedModel: claude-fable-5-1`. The wrapper reads that response in safe
mode with session persistence off. It sends no model prompt. Help examples
are not a model allowlist. Cursor lists Fable 5.1 and does not list Astra.

Anthropic confirms the [Fable 5.1 model ID](https://www.anthropic.com/claude/fable).
The [Agent SDK reference](https://code.claude.com/docs/en/agent-sdk/typescript)
describes model discovery through its initialization response.

A model check does not prove transport access. Agy needs local state and a
localhost port. Elves Grok review needs its runner sandbox. OMP needs its
state directory and configured auth broker. Report a denied resource as a
transport block. Do not change models to fix it. A named Claude Code review
must not become an OMP or Cursor review without a user choice.

Agy reviews and re-reviews always use `/boost` in plan mode. The default
review preference is `gemini-3.8-flash-high` when listed. Each reviewer uses
a separate session from the code writers. If Boost fails or its activation
cannot be confirmed, the route is unavailable. Use an already approved
independent fallback or report a block. Plain Agy does not satisfy review.
Use a supervised Agy terminal seat until headless transport passes a live
qualification. Pass the absolute workspace to all Boost workers. Keep the
seat open while children work, and approve only required review actions.
A parent success or delegation notice is not a final review. Record the
exact commit, session, model, child completion, and findings.
A clean Agy review also needs context coverage. Read changed files, relevant
callers, tests, instructions, and task docs. The host checks the coverage
record against the diff and read evidence. Missing required context blocks
a clean result.

`/grill-me` stays an optional planning interview. See the
[Boost documentation](https://www.antigravity.google/docs/boost/).

## Open it

```bash
hsh
```

That runs `herdr plugin action invoke aigora.lantern.open`. Put `hsh`
from this repo on your `PATH` (for example `ln -s "$PWD/hsh" ~/bin/hsh`).
Run it from your own terminal. Inside the lantern's pane `herdr` is the
mutate-gated wrapper, and opening a second lantern is a change like any
other, so there it asks first rather than doing it.

On Windows there is no symlink step. Either run the action directly:

```powershell
herdr plugin action invoke aigora.lantern.open
```

or put a one-line `hsh.cmd` somewhere on your `PATH`:

```bat
@echo off
herdr plugin action invoke aigora.lantern.open
```

Once it is installed, open it in Herdr with **Ctrl+B, then capital H**.
`prefix+h` is already “focus pane left”, so the binding has to be capital H:

```toml
[[keys.command]]
key = "prefix+H"
type = "plugin_action"
command = "aigora.lantern.open"
description = "Open lantern"
```

Then `herdr server reload-config`. No Herdr restart is needed for plugin
script or config edits; reopen the lantern.

Quit the chat before you upgrade, relink, or reinstall the plugin.
`herdr plugin install` and `herdr plugin link` drop Herdr's record of a
running lantern pane, so that tab stops answering to
`herdr plugin pane focus` and the next open seats a fresh chat beside it.
Close the leftover tab with `herdr pane close <pane_id>` if that happens.

## Where it sits

The first open creates a workspace labelled **🔥 lantern** at your home
directory and seats the chat there as a tab named **home** — suffixed with
what the chat runs, `home · claude · opus` say, so the sidebar says which
CLI and model is answering. The chat's first line names the same. It does not
drop a tab into whatever workspace you are in, and it closes the empty
shell tab the new workspace comes with, so the workspace holds the chat
alone. The lantern in the sidebar is how you find it at a glance.

Every later open reuses it. A chat that is still running is focused
wherever it sits, so moving or renaming that tab is safe. If the chat has
exited, Lantern seats a new one in the same workspace and closes nothing
else. It does not open a second lantern workspace, and two fast key
presses cannot race into two.

Lantern remembers both ids under the plugin state directory
(`workspace.id`, `pane.id`) and checks them before it uses them: Herdr
reuses ids after a restart, so a remembered workspace counts only while it
still carries the `🔥 lantern` label, and a remembered pane only while it
is still a lantern chat. Keep that label if you want the workspace reused
after the chat closes. Rename it and the next open makes a fresh one.

A new workspace lands **last** in the sidebar. There is no pin-to-top;
drag it where you want it.

The chat runs in the plugin state workdir. Home is only where the
workspace sits and the search root the helper is told about
(`HELPER_CWD`). Your repositories keep their own workspaces.

The tab closes when the helper CLI exits, and the lantern workspace goes
with it when that chat was the only tab in it. Herdr does not take Escape
until then; Escape stays inside the CLI.

For Cursor `agent`: **Ctrl+C** (twice if a turn is running), or **Ctrl+D** on an
empty prompt.

## Windows

Herdr ships for Windows, and so does this plugin. It runs the same POSIX shell
files there, through Git Bash. There is no separate Windows code path.

You need:

- Herdr for Windows.
- [Git for Windows](https://git-scm.com/download/win).
- Python 3 through `python3`, `python`, or `py -3`. Lantern stops before any
  seat change if none of these commands works.
- `C:\Program Files\Git\bin` on your user `PATH`. That directory holds
  `sh.exe`, and Herdr starts the plugin with `sh open.sh` and `sh launch.sh`.
  The Git installer does not put it there: its default option adds
  `C:\Program Files\Git\cmd`, which holds `git.exe` and no shell. So this step
  is needed even when Git already works in your terminal. Add that one
  directory. Do not add `C:\Program Files\Git\usr\bin`: it would shadow Windows
  tools such as `find.exe` and `sort.exe`, and the plugin does not need it.
- One helper CLI on `PATH`, the same as anywhere else.

After you add that PATH entry, **stop the Herdr server**, not just the window:

```powershell
herdr server stop
```

Herdr keeps a persistent server, and your panes live inside it. Closing and
reopening the app leaves that server running with the environment it started
with, so it still cannot find `sh` and the action fails with
`program not found`. Stopping the server ends every pane in it, so finish what
is running first.

A new PATH entry also has to reach whatever launches Herdr. The Start menu and
the taskbar are Explorer, and Explorer keeps the environment it started with
too. Sign out and back in, or restart Explorer, before you start Herdr again.
Confirm it took in a new terminal before launching:

```powershell
where sh
```

If that prints `C:\Program Files\Git\bin\sh.exe`, Herdr started from there will
find it. If it prints nothing, the new server will fail the same way.

Check the setup:

```powershell
sh --version
herdr plugin action list
```

The action should report `"platforms":["linux","macos","windows"]`.

Two Windows details worth knowing:

- The `bash` on your `PATH` is probably not Git Bash. Windows ships a
  `bash.exe` stub in `WindowsApps` that launches WSL. This plugin never calls
  `bash`, and neither should anything you add to it.
- The `python3` on your `PATH` is probably the zero-byte Microsoft Store
  alias, which opens the Store instead of running Python. Lantern checks an
  interpreter by running it, so the field snapshot works with `python`, `py`,
  or a real `python3`. If none exists you lose the snapshot and nothing else.

Run Herdr for Windows natively. WSL is not the supported path.

## Tests

```bash
sh tests/smoke.sh
```

On Windows, run it through Git Bash:

```powershell
& 'C:\Program Files\Git\bin\sh.exe' tests/smoke.sh
```

The smoke test also runs `tests/day-boundary.sh` and the model, Gemini model,
Codex job, Field Status, Plan Usage and session cleanup suites. Run the other
three suites separately:

```bash
python tests/teams.py
python tests/agent_switch.py
python tests/desktop.py
```

GitHub Actions (`.github/workflows/tests.yml`) runs on pushes to `main`, on
pull requests, and on demand. On Ubuntu, macOS and Windows it runs
`sh tests/smoke.sh`, then sets up current Python 3 and runs `tests/codex_jobs.py`,
`tests/session_cleanup.py`, `tests/teams.py`, `tests/agent_switch.py` and
`tests/desktop.py`. A separate Ubuntu job runs the `models`, `gemini_models`,
`codex_jobs`, `field_status`, `plan_usage`, `session_cleanup`, `teams`, `desktop`
and `agent_switch` suites from `tests/` on Python 3.9.

## Trust

This runs as your user with your environment. Read `launch.sh`, `lib.sh`, and
`bin/herdr` before installing. Devin `HELPER_PERMISSION=dangerous` skips
Devin’s own approval UI; the herdr wrapper still requires `HERDR_HELPER_OK=1`
for mutating commands.

That wrapper gates mutating `herdr` subcommands only. It is not a sandbox: the
helper CLI it fronts has whatever tools you gave it, as you.

Earlier releases shipped the Lantern Bridge, which answered Telegram,
WhatsApp, and Slack with the same lantern. It was removed in 0.8.0: an
allowlisted sender got a shell on the machine running it, a fair trade for
one person on their own machine and not one for a team. The reasoning is
recorded in [plans/slack-app-discontinued.md](plans/slack-app-discontinued.md).


### Continue after a provider limit

Lantern can start a chosen alternative in a new tab in the same workspace.
It keeps the source agent and its transcript. It never selects another
provider or model on its own.

Save each alternative once with a name and model phrase:

```sh
sh "$HERDR_PLUGIN_ROOT/bin/agent-switch" configure backup --kind codex --model "astra high"
```

When an agent hits a limit, inspect that pane and record the observed limit:

```sh
sh "$HERDR_PLUGIN_ROOT/bin/agent-switch" offer --pane <pane-id> --reason "Session limit reached"
```

The JSON result lists configured alternatives and a token bound to the source
agent. Each alternative reports route availability and quota. Quota stays
`unknown` when the provider has no supported quota reading. A valid model
catalog does not prove that quota remains.

After the user chooses a listed route, write the current task, progress,
remaining work, and required source paths to a private context file. Review
that file before sending it to the chosen provider. Then run:

```sh
sh "$HERDR_PLUGIN_ROOT/bin/agent-switch" start --pane <pane-id> --token <offer-token> --route backup --context-file <private-task-file>
```

The command checks the route again before it creates a tab. It refuses a
working source agent, a changed source session or directory, a changed configured route,
a used offer, or an unavailable route. The command keeps an exact private copy of the task context and sends a
single-line file reference to the new agent. This preserves multiline text
across Windows command wrappers. The original transcript stays in its original tab. The command does
not send that full transcript to another provider.

A switch requires a session ID or a terminal ID with a turn sequence.
Legacy lists without these fields support inspection only. Lantern reserves
the offer before tab creation. It checks the exact replacement and its
visible input prompt before sending one workspace brief and task reference.
The command returns as soon as Herdr sees the new agent start a turn.
If Herdr cannot confirm that start, delivery stays unconfirmed and the
offer stays used. Inspect the returned tab label or pane ID and the saved
offer before continuing. Never repeat an uncertain prompt.

State uses `LANTERN_HERD_STATE_DIR`. Outside Lantern, pass `--state-dir <path>`
before the command. Use `--herdr <path>` to select the Herdr wrapper.
