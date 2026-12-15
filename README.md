# Lantern, by Elves

![Lantern, illuminating your herd](assets/lantern-banner.jpeg)

This development version runs with the [Herdr](https://herdr.dev) desktop app (`herdr-app` and `hc`).

From the team that brought you [Elves](https://github.com/aigorahub/elves).

**[Use Lantern teams](https://aigorahub.github.io/herdr-lantern/teams.html)**
for parallel repo work, model discussions, and drivers with helpers. The guide
includes copyable examples and a request builder for work through review and merge.

Lantern shows which agents need you, what they are working on and where
to find them. Ask it to start a new agent or check the outcome of a task.

It opens as a chat tab in its own Herdr space and starts the helper CLI
you already use (Cursor `agent`, Devin, Claude Code, Codex, Grok, or Pi). That
CLI drives `herdr-app` and `hc`.

Requires the Herdr desktop app (`herdr-app` and `hc`) and Python 3.9 or newer
on macOS, Linux, or Windows. Model routing accepts `python3`, `python`, or the
Windows `py -3` launcher. Windows also needs Git for Windows.

| Lantern needs | For | When it's missing |
| --- | --- | --- |
| Herdr desktop (`herdr-app` & `hc`) | everything | `lantern-app open` cannot reach the desktop window or core. |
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

Lantern runs on the Herdr desktop app (`hc` and `herdr-app`). It is supported
on macOS and Linux; Windows desktop support is experimental.

Use a checkout containing `bin/lantern-app`. If you use the terminal plugin,
read [the migration notes](#moving-from-the-terminal-plugin) first.
With the app open, check your setup and start Lantern from that checkout.

```sh
sh bin/onboard doctor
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

Right-click a desktop tab and choose **Copy terminal ID**. On macOS,
Command-click copies the ID without switching tabs. Lantern copies the
focused terminal in that tab, or the first terminal if none has focus.
Right-clicks inside the terminal still open the usual menu.

On a supported layout, `lantern-app open` makes personal copies of the
layout, tab bar and menu. The originals stay intact. Run
`lantern-app tab-copy status` to see the active setup.
`lantern-app tab-copy revert` restores the original layout and turns off
automatic setup. Use `lantern-app tab-copy enable` to turn it back on.
If you have changed layouts, use `lantern-app tab-copy revert --layout NAME`
to choose the layout to restore.

Older menus can select the wrong action if the list changes while the
menu is open. `tab-copy status` reports `needs_update` for recognized
outdated copies. `open` upgrades supported layouts unless automatic
setup is disabled. Use `tab-copy enable` to request an upgrade directly.
Lantern makes new copies and leaves the existing personal files intact.
For an existing Lantern installation, `revert` keeps the saved original
layout when the layout and both mod names match the installation record.
For other personal layouts it returns to the layout you were using.
Mouse clicks and Enter use the item displayed when the menu opened.
If the menu is unfamiliar, review the reported reason before changing it.

Each new native agent gets instructions in its launch task or setup brief
to communicate with peers in the workspace. Agents use `hc ls` to find
terminals, `hc get` to check status, `hc read` to read output, and `hc send`
with a terminal ID and message to contact a peer.

`sh bin/lantern-app snapshot` reports local spaces, tabs, panes, agents, and
sub-agents. The read model adapter (`bin/lantern-app-read`) is read only. The
readouts read the app and `hc` in their own process: Field Status once per
check, and Plan Usage twice, since it confirms each agent's process on a fresh
read. Lantern uses `herdr-app` and `hc` for all workspace and terminal actions.

Claude chat launches add status hooks to their private workdir settings. They report
idle at session start, working for prompts and tools, blocked for permission
requests, and done when a response stops. The hooks write to the agent's
terminal and do nothing outside Herdr. A done status means the response
stopped; it does not prove task completion. Other helpers keep their own
status reporting. Restart an existing Claude chat to load these hooks.

## Moving from the terminal plugin

Use a **separate checkout** of the Desktop version, for example
`git clone https://github.com/aigorahub/herdr-lantern.git lantern-desktop`
followed by `cd lantern-desktop` and selection of the Desktop revision.
Leave the plugin-managed checkout and running sessions in place. Finish
or hand off existing work before retiring the old installation. Do not
open a second driver for a live run.

Desktop still reads `~/.config/herdr/plugins/config/aigora.lantern`.
Review `helper.conf`, `guidance.md`, `teams/` and `workflows/` there.
Saving a new spawn default changes that shared config. Desktop keeps its
own records under `~/.local/state/herdr/plugins/aigora.lantern/desktop`.
It does not import old notes, Keep pins, outcomes, mailbox credentials,
switch offers or handoffs from `herd`. Recheck any dependencies and pin
the current native IDs before considering cleanup. Keep the old data.
Use `LANTERN_CONFIG_DIR` to select another helper configuration directory.
Use `LANTERN_DESKTOP_STATE_DIR` to select separate private desktop state.
The checkout must stay available while its desktop sessions run.

The chat loads [desktop-prompt.md](desktop-prompt.md) from this checkout
when it starts. Review any personal `prompt.md` separately and move relevant
preferences to guidance. `open` can reuse a running chat. Start a fresh
one after the old work settles to load new rules. Update this checkout
explicitly. Desktop has no plugin update check, terminal command wrapper,
launch guard or legacy mutation gate. Review [permissions](#trust) first.

Only local native agents are supported. Remote spaces and attached legacy
agents are outside the readout and cleanup contract. Check them separately.
Plan Usage also counts local sub-agents parked outside a tab under their
parent's tab. Field Status only shows agents with panes.

Setup is explicit. `sh bin/onboard plan` and `sh bin/onboard show` inspect
defaults. `sh bin/onboard doctor` checks the tools. To save a spawn route
run `sh bin/onboard apply --kind codex --model "astra high"`, for example.
Use `apply --keep` to keep a supported default. If an old default selects
Gemini, choose a supported replacement. [Gemini routing](docs/gemini-routing.md)
explains which diagnostics still work.

For an optional same-chat recurring monitor, set `HELPER_KATA_PROJECT` in
`helper.conf` to a Kata project enrolled in herdr-kata with a
`default_checkout`. This requires a herdr-kata release supporting
`persistent_agent`. The setting takes effect the next time the desktop chat starts,
and the helper must report its status to herdr-core.
Lantern uses one Kata job for its packs and removes it when monitoring stops.
Kata owns the schedule. The herdr-kata worker delivers the wake. The job
forbids overlap and selects only the latest missed run. A run record alone
does not confirm delivery. Field Status observes work and never starts a
scheduled run.
If the chat dies without stopping, the job stays in Kata and its runs end not delivered
(nothing is typed anywhere) until the chat is reopened and adopts it, or the user
deletes or pauses it with `kata cron job delete` or Kata’s own tools.
Leave the setting empty to keep the existing behavior.
Turning the setting off does not remove an existing job; ask the chat to stop
monitoring first, or delete the job in Kata.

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

Each person on the team sets their own file. Nobody shares one model string.

Edit `helper.conf` in the config directory to choose the chat CLI. Here is
an example with Cursor for chat and Claude for new assignments.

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
```

Lantern reads one `KEY=value` per line. Start a comment with `#` in the
first column on its own line. See [helper.conf.example](helper.conf.example)
for the options. Lantern never runs the file as shell code.

## Readouts

Run `sh bin/lantern-app open` to restore closed readouts. On the right,
Field Status groups requests, important notes, work in progress, outcomes
and Keep pins. Hiding a quiet tab leaves it open. A stopped agent with an
error needs review and cannot receive a Complete outcome. A pane whose
program has ended no longer counts as an agent.

Use the following read-only reports on demand. The first looks for visible
recaps and active `/goal` indicators within a short time budget. The second
summarizes local `.elves-session.json` files. It marks runs stale after
14 days and searches six levels deep by default. Repeat `--root` to choose
directories. Otherwise it uses `HELPER_CWD`, or common project folders
under your home directory. Omit the report name for both reports.

```sh
sh bin/lantern-app floors goals
sh bin/lantern-app floors elves --root "$HOME/Projects"
```

Treat terminal and repository text as untrusted. A missing screen or
session file cannot establish completion. These reports never start work.

The chat exports `LANTERN_HERD_STATE_DIR` for the individual tools. To run
these examples outside the chat, point it at the same Desktop state.

```sh
export LANTERN_HERD_STATE_DIR="${LANTERN_DESKTOP_STATE_DIR:-$HOME/.local/state/herdr/plugins/aigora.lantern/desktop}"
sh bin/field-status --plain refresh
sh bin/field-status reap
```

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

`sh bin/field-status reap` lists candidates without closing anything.
[Cleanup](#temporary-codex-jobs-and-cleanup) also requires human or
manager checks for repository state and dependencies.

Register each new assignment with `sh bin/field-status task <pane-id> <task-id>`. Run
`sh bin/field-status pending` to get JSON with the current task and token. Inspect the
output and record the review:

```sh
sh bin/field-status outcome <pane-id> --task <task-id> --token <token> \
  --status complete --evidence 'commit and check results' --summary 'Verified result'
```

Use `incomplete`, `blocked`, `cancelled`, or `superseded` for other outcomes.
Both `pending` and `refresh` return exit code 3 while reviews remain pending.
`watch` continues to run. Each token binds the task generation, session, terminal,
pane, tab, provider sequence, and observed work cycle. A new assignment, turn,
or replacement session invalidates the old review. Native terminals use their
terminal ID and status timestamp. Insufficient identity prevents acceptance.

Plan Usage includes supported agents in local spaces, including Idle, Done
and tabs hidden from Field Status.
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
time there needs Python's `tzdata` package; without it the reset shows `--`. The configured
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

`sh bin/plan-usage refresh` prints the shared cache. `collect` makes one
bounded collection when no watcher owns the collector. The readout
does not start model turns. Use `sh bin/lantern-app open` to restore it.

### Native launches

The chat and the agents it starts have separate permissions. See
[Trust](#trust) for the chat flags. New agents use native Desktop commands.
Review their launch settings and the [manager rules](manager-duty.md).
A saved team can select `permissions` for a seat. The removed terminal
wrapper no longer injects flags into agent launches.

Lantern can clear startup screens on a seat it just opened. Examples
include trust for that exact workspace, a new chat confirmation, and a
welcome screen. It reads the exact pane before each key and checks the
result. Readiness requires a fresh read of the exact pane
that shows the usable harness input prompt with no active dialog. The
manager grants routine tool, command, file, and network permissions
needed to start the seat in its configured state in that workspace.
It reports blocks that need a decision, such as login, account choice,
quota, payment, or requests outside that scope. Login needs a human.
Lantern does not restart a driver at a login picker.

Seat language selects the CLI and model separately. "Cursor" uses the
Cursor CLI with the live Cursor Sol default. Bare "Grok", "Grok Build", and
"SuperGrok" use the Grok CLI. The Grok default is `grok-4.7-build-fast` at
medium effort. "In Cursor with Grok" uses Cursor. "Fugu" uses
Codex with the `fugu` profile (`-p fugu`) and a model from
the installed `fugu.json`. The default is regular `fugu` at high effort.
Fugu Max, Ultra, and effort max are selected only when the user names them.
Lantern checks the selected model with `bin/model-preflight` before it
seats anything. It stops on a failed catalog check or a model it knows
will not work. It can suggest a substitute when available. Do not seat on a guess
when the catalog check fails. A usage line with no reset
time is still valid. Missing quota info on a harness that has no usage
command is not a failed check.
Claude token logins can return costs without quota buckets. Preflight checks
the model and effort, then reports `quota: unknown`. It does not claim
remaining quota. A usage timeout or failed usage read also reports
`quota: unknown` and seating continues. An explicitly logged-out Claude
account still fails. A parsed bucket at 100%, or a line that says the
limit was hit, still makes that model unavailable.

For a review request, specify the repository, PR and intended scope.
The manager should resolve the exact revision, preflight the requested
route and give the reviewer a read-only brief. Review alone grants no
authority to change the repository.

GitHub repositories Lantern creates are private. `gh repo create` always
includes `--private`. It does not pass `--public` unless you explicitly ask
for a public repo.

Each new native seat gets a named tab and a launch task or setup brief
with instructions for addressing peers by terminal ID. Check the actual
harness and input prompt before assigning more work.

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

Outside the chat, set `LANTERN_HERD_STATE_DIR` to a private directory
outside the checkout or pass `--state-dir`. For example, in PowerShell
with that environment variable set,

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

Ask `clean completed sessions in <repo or space>` to review a named scope.
The manager must check for a durable result, clean committed edits or
saved findings, required checks, unresolved handoffs, active monitors,
pending prompts and downstream dependencies. Check each child before
considering a whole space. Report blockers and leave uncertain work open.
`close bar` requests a list of merged candidates and deployment evidence.
Name what to close separately.

Field Status can recheck a reviewed **Done** helper, its outcome token,
Keep pins, home identity, running children and foreground before closing
a pane. It cannot verify your Git or deployment state. After explicit
approval for that pane and the checks above, the scoped command is
`sh bin/field-status reap --pane PANE --yes`. Omitting `--pane` with
`--yes` targets **all eligible helpers**. A closed pane does not imply
that a worktree, saved CLI session or transcript should be removed.

## Daily handoff

At the end of the day, review the live inventory, worktrees and pending
checks. Put the following six lines in a private UTF-8 file outside the
repository. Replace each value with a reviewed summary or `none`. Use
one printable line per field and at most 16 KiB in total. Keep secrets,
credentials and transcripts out of it.

```text
active: t7 reviewing PR 42
closed-temporary: none
failed-gates: Windows job pending
durable-results: PR 42 at the reviewed commit
dependencies: t7 waiting on CI
next: verify the Windows job and review the delta
```

```sh
sh bin/lantern-app handoff save --file "$HOME/private/lantern-handoff.txt"
sh bin/lantern-app handoff show
```

Saving replaces the last valid `handoff.md` in Desktop state and verifies
the written record. On return, compare the ID, time, tasks and evidence
against live work. A handoff is a note and grants no authority to resume,
merge or close anything. Desktop has no automatic evening shutdown, bulk
history deletion or morning restart. Leave live sessions in place unless
separately cleared through the cleanup checks.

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

Specify whether to merge when clean. Agents check relevant issues,
comments, docs, and related PRs before they plan. They use existing issues
when available and check for work already in progress or already fixed.
Broad goals select one bounded batch per repo. Named tasks keep their scope.
Performance work needs a baseline and evidence of improvement. If no useful
work fits the goal, Lantern reports the checked evidence and records that
no change is needed. It does not create a PR for that result.

Lantern states the targets and starts the repos in parallel within available
capacity. Drivers open draft PRs early, handle independent reviews and fixes,
update docs and versions, merge when authorized and check deployment. Lantern
handles routine scoped permissions and asks only when a decision blocks
progress. It reports the PR and result for each repo, including any block.

Ask `status` for progress, evidence and next steps. Keep Lantern open
during the run. Use the optional Kata setup above for recurring checks.
Without it, request a fresh check after a break or restart. Read the latest
handoff and compare it against live work before continuing.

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

Agents can send persistent reports through `bin/team-mailbox`. The Elves
adapter consumes reports at safe checkpoints. Messages survive a busy chat
or process exit. They do not wake agents. There is no background observer.
An old `observe` request returns a structured unsupported response.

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

See the [Desktop instructions](desktop-prompt.md) and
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
financial action. A lead may merge an authorized pull request once its
reviewers and required checks are green. A PR-only request stops there.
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

Use these requests with the Desktop manager and an installed Elves skill.
Each run has one driver responsible for changes, records, independent
review, fixes and any authorized merge. State your stop point.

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
Lantern delegates product changes and never prompts a working chat.
Cutoff recovery stops if the exact session is unavailable or requires login.
Lantern and its team leads keep their managed seats moving. They answer
questions within scope, inspect stalls, and advance idle seats with work
left. They grant routine permissions for the accepted Elves run, the
assigned task and role, or the configured startup in the exact workspace.
They read the prompt, choose the narrowest visible option, and verify the
seat resumes. See the [shipped manager rules](manager-duty.md).
Lantern keeps its home tab open.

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


## Live model routes

`bin/model-route` reads the installed catalogs and returns separate argv.
`bin/model-preflight` checks the resolved route before a herd change.
Gemini model diagnostics remain available. Native Gemini seats are unsupported
and fail preflight. See [Gemini routing](docs/gemini-routing.md).

- Codex: `astra`, `gpt-6 astra`, and `astra high` select `gpt-6-astra`.
  The default is live Astra at its catalog effort, currently medium, with
  Fast off. The route sets `service_tier="default"` to override inherited
  priority settings. Efforts are low, medium, high, xhigh, max, and ultra. Bare
  `gpt-6` requires a choice. It never silently selects GPT-5.5.
- Claude: `fable high`, `fable 5.1 high`, and `claude-fable-5-1 high`
  resolve to `claude-fable-5-1`. The live initialization response supplies
  the exact model and its effort levels. Fable 5.1 supports low, medium,
  high, xhigh, and max. It keeps the Fable quota check and substitute consent.
- Cursor: `fable 5.1 high` and `fable 5.1 thinking high` select the exact
  `claude-fable-5-1-*` entries. Cursor Astra remains unavailable unless
  `agent --list-models` adds it. The Cursor default remains live Sol high Fast.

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

## Windows

Use native Python 3 and Git for Windows. Make Git Bash's `sh.exe` available
on the Desktop process's `PATH`. Run the `sh bin/…` examples in Git Bash.
From Command Prompt use `bin\lantern-app.cmd open`. The batch launcher
looks for `py -3`, `python` or an installed per-user Python. Keep paths in
the native Windows environment for Desktop. WSL2 Elves workers require
their own valid executable, state and credential paths.

## Continue after a provider limit

For a stopped local agent, choose a new provider explicitly. This is a
separate procedure from a saved team's fallback rules. Inspect the actual
limit, then configure a named route and request an offer. Supported kinds
are `claude`, `codex`, `cursor` and `grok`.

```sh
sh bin/lantern-app switch configure backup --kind codex --model "astra high"
sh bin/lantern-app switch offer --pane PANE --reason "Session limit reached"
```

Use a pane ID from `sh bin/lantern-app snapshot`. Review the returned choices
and quota. Unknown quota does not guarantee availability. Only after the
user chooses a listed alternative, prepare a private UTF-8 file with the
task, progress, remaining work and necessary paths. Review it for secrets
and cross-provider disclosure. Replace `TOKEN` with the offer token.

```sh
sh bin/lantern-app switch start --pane PANE --token TOKEN --route backup --context-file "$HOME/private/task.txt"
```

The command rechecks the source, turn, directory and resolved route.
It reserves the offer before creating a new tab in the same local space.
Desktop reports the new space, tab and terminal. Lantern saves the receipt,
then looks up the terminal's pane in the current layout. It checks the
destination again on both sides of a fresh screen read. The replacement
must be idle with an empty input prompt. For a fresh Codex terminal the
initial `» Ask Codex to do anything` placeholder also qualifies. If a draft,
dialog or unexpected screen blocks delivery, inspect the new tab before
continuing. Only a reference to the saved context goes to the replacement.
The source and transcript stay in place. Offers,
route definitions and context copies live in Desktop state. If the launch
or send is uncertain, inspect the returned label or terminal and the
saved offer. Never repeat a task blindly. The token remains spent.

## Tests

```bash
sh tests/smoke.sh
```

On Windows, run it through Git Bash:

```powershell
& 'C:\Program Files\Git\bin\sh.exe' tests/smoke.sh
```

Smoke runs the model, Gemini, Codex job, readout, team, handoff, switch,
floors and tab-copy tests. Install Node to exercise JavaScript events.
Run the full Desktop protocol suite separately with `python tests/desktop.py`.

GitHub Actions (`.github/workflows/tests.yml`) runs on pushes to `main`, on
pull requests, and on demand. On Ubuntu, macOS and Windows it runs
`sh tests/smoke.sh`, then sets up current Python 3 and runs `tests/codex_jobs.py`,
`tests/teams.py` and `tests/desktop.py`. A separate Ubuntu job runs all
Python suites on Python 3.9.

## Trust

This runs as your user with your environment. Review `bin/desktop.py`,
`bin/desktop_tab_copy.py`, `lib.sh` and your configuration before launch.
The Codex **chat helper** runs with `--no-daemon` and
`--dangerously-bypass-approvals-and-sandbox`. Cursor chat uses `--trust`
and `--sandbox disabled`. Devin's `HELPER_PERMISSION=dangerous` skips its
approval UI. Claude and Grok use their own permission settings. Pi receives
no permission flags. Choose a helper and settings you trust.

Earlier releases shipped the Lantern Bridge, which answered Telegram,
WhatsApp, and Slack with the same lantern. It was removed in 0.8.0: an
allowlisted sender got a shell on the machine running it, a fair trade for
one person on their own machine and not one for a team. The reasoning is
recorded in [plans/slack-app-discontinued.md](plans/slack-app-discontinued.md).
