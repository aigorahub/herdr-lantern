---
type: Reference
title: "Learnings"
description: "Record reusable lessons from work on Lantern."
generated: { by: codex/gpt-6.1-terra, at: "2026-12-19T18:52:46Z" }
---

# Learnings

Durable lessons from work on this repository. Reusable beyond one run.

---

## Git Bash on Windows

**`sh.exe` brings its own coreutils.** A plugin command launched straight from
Windows as `["sh", "open.sh"]` still gets `sed`, `grep`, `tr`, `find`, and
`mktemp` from the MSYS runtime, even though `C:\Program Files\Git\usr\bin` is
not on the Windows PATH. Measured with `tests/smoke.sh`, which is heavy in all
five. Do not add PATH scaffolding for them.

**Bare `bash` is a trap on Windows.** `bash` on PATH is usually
`%LOCALAPPDATA%\Microsoft\WindowsApps\bash.exe`, the WSL launcher. Invoking it
starts Linux, not Git Bash. Name `sh` (which is not shimmed by WindowsApps) or
an absolute Git Bash path.

**`python3` on PATH is usually a lie.** Windows ships a zero-byte Microsoft
Store alias at `%LOCALAPPDATA%\Microsoft\WindowsApps\python3.exe`. It satisfies
`command -v python3` and then opens the Store instead of running Python. Detect
an interpreter by running it, not by finding it. A zero-byte size is a cheap
first filter.

**Extensionless wrappers do not intercept native callers.** A PATH-shadowing
wrapper script with no file extension is invisible to a native Windows process,
because PATHEXT resolution skips it and finds the real `.exe` further down the
PATH. Any security gate built on PATH interception needs a `.cmd` sibling on
Windows, or it fails open and silently.

**`cmd.exe /c` does not survive Git Bash.** MSYS rewrites a lone `/c` argument
into the `C:` drive path before cmd.exe sees it, so cmd.exe starts an
interactive shell and the command never runs, with exit status 0. Write
`cmd.exe //c`; the doubled slash arrives as one.

**Do not pass a quoted command string to cmd.exe from Git Bash.** MSYS escapes
embedded double quotes to `\"` on the way to a native program, and cmd.exe
answers `'\"C:\path\thing.cmd\"' is not recognized`. Write the command into a
small batch file and run that file instead.

**Python on Windows cannot execute a script by its shebang.** A test that
hands a program the path of a shell-script stub works everywhere except
Windows, where the stub has to be a batch file. Keep the fixture data in
separate files so both stubs only print it and neither has to quote JSON.

**`text=True` on `subprocess.run` decodes with the locale encoding.** On
Windows that is a code page, so any byte outside it raises UnicodeDecodeError.
Terminal output carries box drawing, arrows, and emoji. Pass
`encoding="utf-8", errors="replace"` whenever the output is terminal text.

**`git checkout-index -f -a` will not rewrite a file whose stat information
matches**, even with `-f`. `git ls-files --eol` showing `i/lf w/crlf` with the
right attributes is the signature. The documented renormalization recipe ends
in `git reset --hard`; where that is not allowed, rewriting the bytes directly
is narrower and safer.

---

## Herdr plugins

**Item ids must be unique inside a plugin.** Action ids, pane ids, and link
handler ids can each appear once, whatever their `platforms` lists say. So a
plugin cannot ship a POSIX action and a Windows action under one id, and any
key binding that names an action id pins that id to a single command. Per-item
`platforms` can only narrow where an entry runs, not select between entries.

**Herdr installs a plugin whose `platforms` exclude the host.** The install and
the enable both succeed, and `herdr plugin action list` reports the declared
platforms. The exclusion shows up at invoke time, not install time. Read the
`platforms` field in `action list` rather than trusting that an installed
plugin is a usable one.

---

## Elves staging

**The plan parser wants canonical headings.** Batch sections must be
`### Batch N: Name` (`^###?\s+Batch\s+\[?([0-9]+)\]?`), and each needs an
explicit `**Acceptance criteria**` label before the `- [ ] B#-A#: text` rows.
`### B1: Name` parses as no batch at all and fails staging with
`plan_batch_required` plus one `session_batch_missing_in_plan` per batch.

---

## Live agent catalogs

**Use catalog IDs, not display names.** Codex lists Fast as a display name and
`priority` as its service tier ID. A launcher must use the ID in
`service_tier`. Derive it from the same live model row that matched the model.
Stop when the catalog has no one clear ID.

**A quota check is not an argv check.** Claude usage can prove that a bucket
has capacity. It cannot prove that a model alias or effort exists. Check both
the usage result and the installed CLI help before a seat is available.

**A usage line does not need a reset time.** Claude now prints
`Current session: 0% used` with no reset. Treat the percent as the check.
Fail only when a parsed bucket is exhausted, the model is absent, or the
usage command itself failed. Do not require every bucket or a reset just
to pass. Harnesses with no quota command stay catalog-only.


## Team reports

Herdr event subscriptions own their socket connection. Subscribe first, then
request the reconciliation snapshot on a separate connection. Retain bounded
events while the snapshot arrives. Events do not prove task completion.

A durable claim must fit the consumer response limit before storage changes.
Bound the complete serialized batch, including sender identity and receipt.
Use ASCII JSON escapes for portable redirected output.

Registration spans the credential file and SQLite. Test process exit between
those writes. Retry must preserve the original token and output file.

Retirement needs a retained inspection path. Remove delivery authority without
removing the evidence needed to resolve unfinished work.
