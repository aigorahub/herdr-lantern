#!/bin/sh
# Fast checks: syntax, config parse, herdr wrapper gate.
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
cd "$root"

fail() {
    printf 'FAIL: %s\n' "$1" >&2
    exit 1
}

for f in launch.sh open.sh evening.sh lib.sh bin/herdr bin/model-route bin/model-preflight bin/codex-headless bin/onboard bin/plan-usage hsh install.sh tests/day-boundary.sh tests/smoke.sh; do
    sh -n "$f" || fail "sh -n $f"
done

# Bash 3.2 on macOS pairs ASCII apostrophes while scanning a command
# substitution, even inside the appendix heredoc. Keep prose there quote-free.
awk '
    /^appendix=\$\($/ { in_appendix = 1; next }
    in_appendix && /^EOF$/ { found_end = 1; exit }
    in_appendix && index($0, sprintf("%c", 39)) { exit 1 }
    END { if (!found_end) exit 1 }
' "$root/launch.sh" || fail "ASCII apostrophe in launch appendix heredoc"

sh "$root/tests/day-boundary.sh" || fail "day-boundary workflow tests"

# shellcheck disable=SC1091
. "$root/lib.sh"

tmp=$(mktemp)
err=$(mktemp)
onboard_cli=
fake=
fake_prompt=
fake_start=
fake_ws=
fake_cmd=
fake_py=
fake_agents=
argv_dir=
open_dir=
elves_tmp=
update_dir=
model_dir=
trap 'rm -f "$tmp" "$err"; [ -n "$onboard_cli" ] && rm -rf "$onboard_cli"; [ -n "$fake" ] && rm -rf "$fake"; [ -n "$fake_prompt" ] && rm -rf "$fake_prompt"; [ -n "$fake_start" ] && rm -rf "$fake_start"; [ -n "$fake_ws" ] && rm -rf "$fake_ws"; [ -n "$fake_cmd" ] && rm -rf "$fake_cmd"; [ -n "$fake_py" ] && rm -rf "$fake_py"; [ -n "$fake_agents" ] && rm -rf "$fake_agents"; [ -n "$argv_dir" ] && rm -rf "$argv_dir"; [ -n "$open_dir" ] && rm -rf "$open_dir"; [ -n "$elves_tmp" ] && rm -rf "$elves_tmp"; [ -n "$update_dir" ] && rm -rf "$update_dir"; [ -n "$model_dir" ] && rm -rf "$model_dir"' EXIT

printf '\357\273\277# settings\r\nHELPER_AGENT="claude"\r\n' >"$tmp"
helper_parse_conf "$tmp" && [ "$HELPER_AGENT" = claude ] || fail "UTF-8 BOM before a comment"
printf '\357\273\277HELPER_AGENT="codex"\n' >"$tmp"
helper_parse_conf "$tmp" && [ "$HELPER_AGENT" = codex ] || fail "UTF-8 BOM before a setting"
printf '# settings\n\357\273\277HELPER_AGENT="codex"\n' >"$tmp"
if helper_parse_conf "$tmp" 2>/dev/null; then
    fail "only the first line may start with a BOM"
fi

printf '%s\n' 'HELPER_AGENT="devin"' 'HELPER_SPAWN_KIND="claude"' \
    'HELPER_SPAWN_MODEL="cursor grok 4.6 high fast"' \
    'HELPER_SPAWN_EFFORT="high"' >"$tmp"
HELPER_AGENT=""
HELPER_SPAWN_KIND=""
HELPER_SPAWN_MODEL=""
HELPER_SPAWN_EFFORT=""
helper_parse_conf "$tmp" || fail "parse good conf"
[ "$HELPER_AGENT" = devin ] || fail "parsed HELPER_AGENT"
[ "$HELPER_SPAWN_KIND" = claude ] || fail "parsed HELPER_SPAWN_KIND"
[ "$HELPER_SPAWN_MODEL" = "cursor grok 4.6 high fast" ] ||
    fail "parsed HELPER_SPAWN_MODEL"
[ "$HELPER_SPAWN_EFFORT" = high ] || fail "parsed HELPER_SPAWN_EFFORT"

helper_conf_set "$tmp" HELPER_SPAWN_KIND cursor || fail "conf set kind"
helper_conf_set "$tmp" HELPER_SPAWN_MODEL "5.6 sol high fast" ||
    fail "conf set model"
HELPER_SPAWN_KIND=""
HELPER_SPAWN_MODEL=""
helper_parse_conf "$tmp" || fail "parse after conf set"
[ "$HELPER_SPAWN_KIND" = cursor ] || fail "conf set did not replace kind"
[ "$HELPER_SPAWN_MODEL" = "5.6 sol high fast" ] ||
    fail "conf set did not replace model"
if helper_conf_set "$tmp" HELPER_SPAWN_MODEL 'bad; rm' 2>/dev/null; then
    fail "conf set accepted an unsafe value"
fi
if helper_conf_set "$tmp" HELPER_SPAWN_MODEL 'foo"bar' 2>/dev/null; then
    fail "conf set accepted a quote"
fi
if helper_conf_set "$tmp" HELPER_SPAWN_MODEL "$(printf 'foo\nHELPER_SPAWN_KIND=grok')" \
    2>/dev/null; then
    fail "conf set accepted a newline"
fi
if helper_conf_set "$tmp" EVIL 1 2>/dev/null; then
    fail "conf set accepted an unknown key"
fi

[ "$(helper_normalize_spawn_kind agent)" = cursor ] ||
    fail "agent should normalize to cursor"
[ "$(helper_normalize_spawn_kind grok-build)" = grok ] ||
    fail "grok-build should normalize to grok"
[ "$(helper_normalize_spawn_kind 'Grok Build')" = grok ] ||
    fail "Grok Build should normalize to grok"
[ "$(helper_normalize_spawn_model grok 'Grok Build')" = "" ] ||
    fail "Grok Build as a model should store the live default"
[ "$(helper_normalize_spawn_model cursor 'cursor grok 4.6 high fast')" = \
    "cursor grok 4.6 high fast" ] ||
    fail "a Cursor model phrase should stay a phrase"
helper_plugin_id_listed '{"id":"aigora.lantern"}' aigora.lantern ||
    fail "plugin list JSON should match aigora.lantern"
helper_plugin_id_listed "$(printf 'aigora.lantern\tenabled')" aigora.lantern ||
    fail "plugin list should recognize a tab after the id"
if helper_plugin_id_listed 'aigora.lantern-preview' aigora.lantern; then
    fail "a longer plugin id should not match aigora.lantern"
fi
if helper_plugin_id_listed 'aigoraXlantern' aigora.lantern; then
    fail "a regex wildcard should not match aigora.lantern"
fi
HELPER_SPAWN_KIND=cursor
HELPER_SPAWN_MODEL="cursor grok 4.6 high fast"
HELPER_SPAWN_EFFORT=""
[ "$(helper_spawn_summary)" = "cursor · cursor grok 4.6 high fast" ] ||
    fail "spawn summary with a model"
HELPER_SPAWN_MODEL=""
[ "$(helper_spawn_summary)" = "cursor · live default" ] ||
    fail "spawn summary without a model"

onboard_dir=$(mktemp -d)
onboard_state=$onboard_dir/state
[ "$(helper_onboard_needed "$onboard_state")" = 1 ] ||
    fail "a new install should need first-run setup"
[ ! -f "$onboard_state/onboarded" ] ||
    fail "first-run setup should not mark onboarded yet"
helper_onboard_mark "$onboard_state" || fail "onboard mark"
[ "$(helper_onboard_needed "$onboard_state")" = 0 ] ||
    fail "a marked install should not interview again"
rm -rf "$onboard_dir"

onboard_cli=$(mktemp -d)
onboard_out=$(mktemp)
mkdir "$onboard_cli/linked"
printf '%s\n' 'HELPER_SPAWN_KIND="grok"' >"$onboard_cli/settings"
if ln -s ../settings "$onboard_cli/linked/helper.conf" 2>/dev/null && [ -L "$onboard_cli/linked/helper.conf" ]; then
    sh "$root/bin/onboard" --config-dir "$onboard_cli/linked" apply --kind codex >"$onboard_out" ||
        fail "onboard apply through a symlink"
    [ -L "$onboard_cli/linked/helper.conf" ] && grep -q '^HELPER_SPAWN_KIND="codex"' "$onboard_cli/settings" ||
        fail "onboard apply should update the target and preserve the link"
    [ ! -e "$onboard_cli/.lantern/apply.lock" ] ||
        fail "onboard apply should keep the lock in the Lantern config directory"
fi

sh "$root/bin/onboard" --config-dir "$onboard_cli" --state-dir "$onboard_cli/state" \
    apply --kind agent --model "cursor grok 4.6 high fast" >"$onboard_out" ||
    fail "onboard apply"
grep -q '^kind: cursor$' "$onboard_out" || fail "onboard apply should store cursor"
grep -q '^model: cursor grok 4.6 high fast$' "$onboard_out" ||
    fail "onboard apply should store the model phrase"
[ -f "$onboard_cli/state/onboarded" ] || fail "onboard apply should mark onboarded"
sh "$root/bin/onboard" --config-dir "$onboard_cli" --state-dir "$onboard_cli/state" \
    apply --kind "Grok Build" --model "Grok Build" >"$onboard_out" ||
    fail "onboard apply Grok Build"
grep -q '^kind: grok$' "$onboard_out" || fail "Grok Build should store kind grok"
grep -q '^model: $' "$onboard_out" || fail "Grok Build should store an empty model"
grep -q '^summary: grok · live default$' "$onboard_out" ||
    fail "Grok Build should use the live Grok default"
sh "$root/bin/onboard" --config-dir "$onboard_cli" --state-dir "$onboard_cli/state" \
    show >"$onboard_out" || fail "onboard show"
grep -q '^summary: grok · live default$' "$onboard_out" ||
    fail "onboard show should print the stored default"
sh "$root/bin/onboard" --config-dir "$onboard_cli" --state-dir "$onboard_cli/state" \
    plan >"$onboard_out" || fail "onboard plan"
grep -q '^onboarded: yes$' "$onboard_out" || fail "onboard plan should see the marker"
sh "$root/bin/onboard" --config-dir "$onboard_cli" --state-dir "$onboard_cli/state" \
    apply --kind claude --effort high >"$onboard_out" || fail "onboard apply effort alone"
grep -q '^summary: claude · live default · high$' "$onboard_out" ||
    fail "onboard should show effort with the live default"
sh "$root/bin/onboard" --config-dir "$onboard_cli" --state-dir "$onboard_cli/state" \
    doctor >"$onboard_out" || true
grep -q '^herdr:' "$onboard_out" || fail "onboard doctor should report herdr"
grep -q '^python:' "$onboard_out" || fail "onboard doctor should report python"

# Desktop chat has the app and core commands, even when legacy Herdr is absent.
(
    unset HERDR_PLUGIN_ROOT HERDR_PLUGIN_CONFIG_DIR HERDR_PLUGIN_STATE_DIR
    export LANTERN_CONFIG_DIR="$onboard_cli/desktop config"
    export LANTERN_DESKTOP_STATE_DIR="$onboard_cli/desktop state"
    mkdir -p "$onboard_cli/bin"
    for tool in hc herdr-app codex; do
        printf '%s\n' '#!/bin/sh' 'exit 0' > "$onboard_cli/bin/$tool"
        chmod +x "$onboard_cli/bin/$tool"
    done
    export desktop_path="$PATH"
    export PATH="$onboard_cli/bin:$PATH"
    sh "$root/bin/onboard" apply --kind codex --model gpt-6.2-sol >"$onboard_out" ||
        fail "desktop onboard apply"
    [ -f "$LANTERN_CONFIG_DIR/helper.conf" ] && [ -f "$LANTERN_DESKTOP_STATE_DIR/onboarded" ] ||
        fail "desktop onboard should write the selected config and state"
    sh "$root/bin/onboard" show >"$onboard_out" || fail "desktop onboard show"
    grep -q '^model: gpt-6.2-sol$' "$onboard_out" || fail "desktop onboard should read the saved model"
    sh "$root/bin/onboard" plan >"$onboard_out" || fail "desktop onboard plan"
    grep -q '^hc: found$' "$onboard_out" && grep -q '^herdr-app: found$' "$onboard_out" ||
        fail "desktop onboard plan should report app and core"
    sh "$root/bin/onboard" doctor >"$onboard_out" || fail "desktop onboard doctor"
    grep -q '^hc: ok$' "$onboard_out" && grep -q '^herdr-app: ok$' "$onboard_out" ||
        fail "desktop onboard doctor should verify app and core"
    if grep -q '^herdr:' "$onboard_out"; then
        fail "desktop onboard doctor should not require legacy Herdr"
    fi

    # Keep installed helpers off PATH so each stand-in is the only candidate.
    desktop_python=$(helper_detect_python) || fail "desktop onboarding needs Python 3"
    export desktop_python
    printf '%s\n' '#!/bin/sh' 'PATH="$desktop_path" exec $desktop_python "$@"' >"$onboard_cli/bin/python3"
    chmod +x "$onboard_cli/bin/python3"
    export PATH="$onboard_cli/bin:/usr/bin:/bin"
    mv "$onboard_cli/bin/codex" "$onboard_cli/bin/gemini"
    if sh "$root/bin/onboard" doctor >"$onboard_out"; then
        fail "Gemini alone cannot launch desktop chat"
    fi
    grep -qi 'gemini.*desktop' "$onboard_out" || fail "doctor should explain the Gemini desktop limit"
    mv "$onboard_cli/bin/gemini" "$onboard_cli/bin/cursor-agent"
    sh "$root/bin/onboard" plan >"$onboard_out" || fail "desktop Cursor plan"
    listed_helper=$(sed -n 's/^helpers: //p' "$onboard_out")
    sh "$root/bin/onboard" apply --kind "$listed_helper" >"$onboard_out" ||
        fail "desktop apply with planned helper $listed_helper"
    grep -q '^kind: cursor$' "$onboard_out" || fail "planned helper $listed_helper should store cursor"
    sh "$root/bin/onboard" doctor >"$onboard_out" || fail "desktop doctor missed cursor-agent"
    grep -q '^helpers: agent$' "$onboard_out" || fail "doctor should list cursor-agent as agent"
)

rm -f "$onboard_out"

printf '%s\n' 'HELPER_AGENT="devin; rm -rf /"' >"$tmp"
if helper_parse_conf "$tmp" 2>/dev/null; then
    fail "accepted unsafe value"
fi

printf '%s\n' 'EVIL=1' >"$tmp"
if helper_parse_conf "$tmp" 2>/dev/null; then
    fail "accepted unknown key"
fi

HELPER_AGENT=""
HELPER_MODEL=""
HELPER_EFFORT=""
HELPER_CWD=""
HELPER_SPAWN_KIND=""
HELPER_SPAWN_MODEL=""
HELPER_SPAWN_EFFORT=""
HELPER_PERMISSION=""
HELPER_EXTRA_ARGS=""
helper_parse_conf "$root/helper.conf.example" ||
    fail "helper.conf.example should parse"

for guide in README.md howto.html docs/index.html; do
    grep -qE 'lantern-app kata doctor(<|`)' "$root/$guide" || fail "missing Kata doctor example in $guide"
    grep -qF 'lantern-app kata doctor ab12' "$root/$guide" || fail "missing Kata issue check in $guide"
    awk '
        /^([[:space:]]*<pre>)?HELPER_AGENT="agent"/ { example = 1 }
        example && /^```/ { exit }
        example {
            sub(/^.*<pre>/, "")
            end = sub(/<\/pre>.*$/, "")
            if (/^HELPER_KATA_(RUNTIME|INBOX|PROJECT_UID)=/) exit 1
            sub(/^# HELPER_KATA_/, "HELPER_KATA_")
            print
            if (end) exit
        }
    ' "$root/$guide" >"$tmp" || fail "$guide must comment out desktop-only keys for the v0.21.0 plugin"
    (
        HELPER_KATA_PROJECT=missing
        HELPER_KATA_RUNTIME=missing
        HELPER_KATA_INBOX=missing
        helper_parse_conf "$tmp" && [ -z "$HELPER_KATA_PROJECT" ] &&
            [ -z "$HELPER_KATA_RUNTIME" ] && [ -z "$HELPER_KATA_INBOX" ]
    ) || fail "helper.conf example in $guide should parse with Kata off"
done

[ "$(helper_expand_tilde '~')" = "$HOME" ] || fail "expand ~"
[ "$(helper_normalize_root '~/')" = "$HOME" ] || fail "normalize ~/"
[ "$(helper_normalize_root "$HOME/")" = "$HOME" ] || fail "normalize HOME/"

# helper_native_path is what herdr gets. Identity without cygpath, a
# drive-letter path with it.
native_home=$(helper_native_path "$HOME")
if command -v cygpath >/dev/null 2>&1; then
    case $native_home in
    [A-Za-z]:\\*) ;;
    *) fail "helper_native_path should produce a Windows path (got $native_home)" ;;
    esac
else
    [ "$native_home" = "$HOME" ] ||
        fail "helper_native_path should be identity here (got $native_home)"
fi
# helper_posix_path exists because Herdr on Windows reports the plugin root as
# an extended-length path. The shell reads \\?\C:\path, but appending a child
# gives a form Windows rejects, and the Python snapshot then fails silently.
if command -v cygpath >/dev/null 2>&1; then
    posix_root=$(helper_posix_path '\\?\C:\src\herdr-lantern')
    case $posix_root in
    /*) ;;
    *) fail "helper_posix_path should return a POSIX path (got $posix_root)" ;;
    esac
    case $posix_root in
    *'\\?\'*) fail "helper_posix_path left the extended-length prefix" ;;
    esac
else
    [ "$(helper_posix_path "$HOME")" = "$HOME" ] ||
        fail "helper_posix_path should be identity here"
fi
grep -q 'plugin_root=$(helper_posix_path "$plugin_root")' "$root/launch.sh" ||
    fail "launch.sh should normalise the plugin root"
grep -q 'plugin_root=$(helper_posix_path "$plugin_root")' "$root/open.sh" ||
    fail "open.sh should normalise the plugin root"

# launch.sh tests the search root with [ -d ], so that one must stay POSIX.
[ "$(helper_normalize_root "$HOME")" = "$HOME" ] ||
    fail "helper_normalize_root must not convert the path form"
grep -q 'helper_native_path "$HOME"' "$root/open.sh" ||
    fail "open.sh should hand herdr the native path form"

# helper_resolve_real_herdr has to cope with the Windows form of
# HERDR_BIN_PATH, which arrives with backslashes and a drive letter.
resolve_dir=$(mktemp -d)
printf '%s\n' '#!/bin/sh' 'exit 0' >"$resolve_dir/herdr"
chmod +x "$resolve_dir/herdr"
if command -v cygpath >/dev/null 2>&1; then
    win_herdr=$(cygpath -w "$resolve_dir/herdr")
    got=$(HERDR_REAL= HERDR_BIN_PATH="$win_herdr" \
        helper_resolve_real_herdr "$root/bin") ||
        fail "resolve should accept a Windows HERDR_BIN_PATH"
    [ -x "$got" ] || fail "resolved herdr is not runnable (got $got)"
fi
# The plugin's own wrapper must never be returned as the real binary.
got=$(HERDR_REAL= HERDR_BIN_PATH="$root/bin/herdr" \
    helper_resolve_real_herdr "$root/bin") || got=
case $got in
"$root/bin/herdr")
    fail "resolve returned the plugin wrapper as the real herdr"
    ;;
esac

# The wrapper has to win `command -v herdr` even when the plugin's bin
# directory is already on the inherited PATH. It used to keep that inherited
# position while helper_extend_user_path put /usr/local/bin and
# /opt/homebrew/bin in front of it, so a bare `herdr` reached the real binary
# and the mutate gate never ran. prompt.md permits a bare `herdr`.
front_got=$(
    PATH="$resolve_dir:$root/bin:/usr/bin:/bin"
    export PATH
    helper_extend_user_path
    helper_force_front_path "$root/bin"
    command -v herdr
) || front_got=
[ "$front_got" = "$root/bin/herdr" ] ||
    fail "the wrapper must resolve first even when its dir was already on PATH (got $front_got)"
# And the real binary must still be reachable, or the wrapper has nothing to
# exec: helper_resolve_real_herdr strips this directory back out, so every
# copy of it has to be gone.
front_real=$(
    PATH="$resolve_dir:$root/bin:/usr/bin:/bin"
    export PATH
    helper_extend_user_path
    helper_force_front_path "$root/bin"
    HERDR_REAL= HERDR_BIN_PATH="$root/bin/herdr" helper_resolve_real_herdr "$root/bin"
) || front_real=
case $front_real in
'' | "$root/bin/herdr")
    fail "resolve should still find a real herdr behind the wrapper (got $front_real)"
    ;;
esac
grep -q 'helper_force_front_path "$plugin_root/bin"' "$root/launch.sh" ||
    fail "launch.sh should force the wrapper to the front of PATH"
grep -q 'helper_relay_agent_start' "$root/bin/herdr" ||
    fail "bin/herdr should relay agent start for Codex unattended flag positioning"
rm -rf "$resolve_dir"

# The plugin must never invoke bare `bash`. On Windows the bash on PATH is the
# WSL launcher in WindowsApps, so that call would start Linux. Herdr runs these
# files with `sh`, and nothing here needs more than that.
if grep -vE '^[[:space:]]*#' "$root/launch.sh" "$root/open.sh" \
    "$root/lib.sh" "$root/bin/herdr" |
    grep -qE '(^|[^A-Za-z_/-])bash([^A-Za-z_]|$)'; then
    fail "plugin shell code must not invoke bare bash"
fi
if grep -q 'WindowsApps' "$root/lib.sh"; then
    fail "lib.sh must not put WindowsApps on PATH"
fi
grep -q 'CLAUDE.md' "$root/launch.sh" || fail "launch writes CLAUDE.md"

# prompt.md is the other half of the gate: bin/herdr blocks the command, and
# this file says when the lantern may rerun it. A ready-to-run prefixed line
# is how an agent ends up typing into other people's panes for a request
# nobody made.
if grep -q 'HERDR_HELPER_OK=1 herdr' "$root/prompt.md"; then
    fail "prompt.md should not hand out a prefixed herdr command to paste"
fi
for gated_verb in prompt send-keys start focus close remove; do
    grep -qF "$gated_verb" "$root/prompt.md" ||
        fail "prompt.md does not name $gated_verb as gated"
    grep -qF "$gated_verb" "$root/launch.sh" ||
        fail "the launch.sh appendix does not name $gated_verb as gated"
done

# A request is an instruction. The lantern acts on it and asks only when
# the ask itself is unclear. Both instruction surfaces have to carry that
# rule and the short list of cases that still stop for a question, or one
# of them quietly goes back to asking permission for work the user
# already asked for.
for route_file in prompt.md launch.sh; do
    grep -qF 'bin/onboard apply' "$root/$route_file" ||
        fail "$route_file does not tell the lantern how to store a spawn default"
    grep -qF 'just name a repo' "$root/$route_file" ||
        fail "$route_file does not say a nameless-kind open uses the spawn default"
done
grep -qF 'User spawn default is' "$root/launch.sh" ||
    fail "launch.sh does not inject the user spawn default"
grep -qF 'First-run setup is needed' "$root/launch.sh" ||
    fail "launch.sh does not carry the first-run interview"
grep -qF 'id="agent-onboard"' "$root/docs/index.html" ||
    fail "docs/index.html is missing the paste-this-to-your-agent block"
if awk '/id="agent-onboard"/,/<\/code>/' "$root/docs/index.html" |
    grep -qF 'HERDR_PLUGIN_ROOT'; then
    fail "the paste block must not use lantern-only env from the outer agent"
fi
grep -qF 'switch to the new Lantern tab' "$root/docs/index.html" ||
    fail "the paste block does not hand first-run to the lantern chat"
grep -qF 'Grok Build → `--kind grok`' "$root/launch.sh" ||
    fail "launch.sh does not map Grok Build to --kind grok with no model"
grep -qF 'Grok Build → `--kind grok`' "$root/prompt.md" ||
    fail "prompt.md does not map Grok Build to --kind grok with no model"
grep -qF 'HELPER_SPAWN_MODEL' "$root/helper.conf.example" ||
    fail "helper.conf.example does not include HELPER_SPAWN_MODEL"
grep -qF 'herdr plugin install aigorahub/herdr-lantern' "$root/install.sh" ||
    fail "install.sh does not install from GitHub"

for route_file in prompt.md launch.sh; do
    grep -qF 'Do what they asked' "$root/$route_file" ||
        fail "$route_file does not tell the lantern to act on a request"
    grep -qF 'A request is an instruction' "$root/$route_file" ||
        fail "$route_file does not say a request is an instruction"
    grep -qF 'Would you like me to?' "$root/$route_file" ||
        fail "$route_file does not forbid asking permission for work"
    for ask_case in 'does not resolve' 'clean up'; do
        grep -qF "$ask_case" "$root/$route_file" ||
            fail "$route_file does not keep the $ask_case ask-first case"
    done
    # Unclear is the only reason to ask. A destructive action the user
    # named is still a clear request, and this is the carve-out that
    # grew back once already. One literal phrase is not enough of a
    # guard: the same rule reworded reads the same to the lantern.
    if grep -qiE 'destroys work|destructive|cannot be undone|hard to get back' \
        "$root/$route_file"; then
        fail "$route_file makes a destructive action its own reason to ask"
    fi
    grep -qF 'are not exceptions' "$root/$route_file" ||
        fail "$route_file does not say closing and killing are not exceptions"
    if grep -qF 'Would you like me to open the tab?' "$root/$route_file"; then
        fail "$route_file still asks permission to open a tab"
    fi
    # Seating is the route the change names first, and it is the one
    # with a preflight step in front of it, so it is the easiest place
    # for confirm-first wording to survive the rewrite.
    if grep -qiE 'confirm a seat|seat confirmation|seat plan you confirm' \
        "$root/$route_file"; then
        fail "$route_file still waits for a seat confirmation"
    fi
    if grep -qiF 'Would you like me to walk you there?' "$root/$route_file"; then
        fail "$route_file still uses the old walk confirmation"
    fi
done
# The routes a wrong guess used to stop on are the ones a rewrite puts
# a confirmation back into, and they can grow one without ever saying
# "destroys work". Pin the rows themselves.
for route_row in '"close finances"' '"make a worktree"' '"list/install plugins"'; do
    row=$(grep -F "$route_row" "$root/prompt.md") ||
        fail "prompt.md lost the $route_row route"
    case $row in
    *"only after confirmation"* | *"confirm the resolved"* | *"Confirm the resolved"*)
        fail "the $route_row route waits for a confirmation again"
        ;;
    esac
done
# The two rules that survive: an unnamed target is not a request, and
# the lantern never closes its own home.
grep -qF '"Clean up" / "I' "$root/prompt.md" ||
    fail "prompt.md no longer refuses an unnamed clean up"
grep -qF 'Never close Lantern home' "$root/prompt.md" ||
    fail "prompt.md must still protect the lantern home tab"
# Disposable Codex work has a distinct route. The durable seat remains the
# default, and cleanup cannot race ahead of saved work or its consumers.
for policy_file in prompt.md launch.sh herd-workflows.md; do
    grep -qF 'codex-headless' "$root/$policy_file" ||
        fail "$policy_file does not carry the headless Codex route"
    grep -qF 'codex exec --ephemeral' "$root/$policy_file" ||
        fail "$policy_file does not require ephemeral Codex execution"
    grep -qiF 'steering' "$root/$policy_file" ||
        fail "$policy_file does not preserve interactive agents for steering"
    grep -qiE 'committed|saved durably|saved at a durable' "$root/$policy_file" ||
        fail "$policy_file cleanup does not require durable results"
    grep -qiF 'depend' "$root/$policy_file" ||
        fail "$policy_file cleanup does not check live dependencies"
done
for day_file in prompt.md launch.sh herd-workflows.md README.md; do
    grep -qF 'hsh morning' "$root/$day_file" ||
        fail "$day_file does not document morning startup"
    grep -qF 'hsh evening' "$root/$day_file" ||
        fail "$day_file does not document evening shutdown"
done
# One person's folders, tabs, and model picks belong in their private
# prompt.md and helper.conf, not in what every install ships. Scan every
# file except the changelog history and this test. find, not git ls-files:
# the suite also runs from a plain copy with no .git. A worktree has a .git
# file that holds its own path, so that file is skipped too. find exits
# nonzero whenever one grep batch finds nothing, so keep the output and
# ignore only the status.
personal_hits=$(find "$root" -type f \
    ! -path '*/.git/*' ! -path "$root/.git" ! -path '*/__pycache__/*' \
    ! -path '*/.pytest_cache/*' ! -path '*/assets/*' \
    ! -path "$root/state/*" ! -path "$root/output/*" \
    ! -path "$root/CHANGELOG.md" ! -path "$root/tests/smoke.sh" \
    -exec grep -liE 'daily[- ]tasks' {} + 2>/dev/null) || :
[ -z "$personal_hits" ] ||
    fail "shipped files carry a personal Daily-Tasks setting: $personal_hits"
grep -qF 'evening-handoff.md' "$root/launch.sh" ||
    fail "launch does not load the durable evening handoff"
if grep -qF -- '--dangerously-bypass-approvals-and-sandbox' "$root/bin/codex_headless.py"; then
    # One occurrence is the explicit forbidden-argv guard, never constructed
    # argv. Pin the safe permissions directly as well.
    grep -qF 'forbidden = {"resume", "fork", "--dangerously-bypass-approvals-and-sandbox"}' \
        "$root/bin/codex_headless.py" || fail "headless Codex accepts dangerous bypass"
fi
grep -qF '["-s", "read-only"]' "$root/bin/codex_headless.py" ||
    fail "headless research is not read-only"
grep -qF '["--approve-for-me"]' "$root/bin/codex_headless.py" ||
    fail "headless updates do not use reviewed workspace write"
grep -qF 'Never close the Lantern home workspace' "$root/launch.sh" ||
    fail "runtime cleanup rule does not protect the Lantern home workspace"
# The walkthroughs describe the same posture to the user. Nothing kept
# them honest before.
for doc_file in README.md howto.html docs/index.html; do
    if grep -qiE 'destroys work|destroy work' "$root/$doc_file"; then
        fail "$doc_file still tells the user a destructive action asks first"
    fi
done
grep -qF 'then run it' "$root/prompt.md" ||
    fail "prompt.md does not tell the lantern to run the seat plan"
grep -qF '"walk me there"' "$root/prompt.md" ||
    fail "prompt.md no longer accepts the old input alias"

# Seated agents start without ordinary approval stops. The per-kind flags
# have to appear everywhere the lantern is told how to start an agent —
# the prompt and the pane appendix. Codex is unattended
# (--dangerously-bypass-approvals-and-sandbox). Claude, Grok, and Cursor
# stay smart-auto. bypassPermissions, --yolo, and --always-approve stay
# named as gated by an explicit request or saved choice. (--force is gated
# too, but launch.sh passes it legitimately for the helper CLI's own
# dangerous tier, so a grep for it proves nothing.)
for seat_file in prompt.md launch.sh; do
    for seat_args in '--permission-mode auto' '--auto-review --trust' \
        '--dangerously-bypass-approvals-and-sandbox'; do
        grep -qF -- "$seat_args" "$root/$seat_file" ||
            fail "$seat_file does not pass $seat_args on agent start"
    done
    if grep -qF -- '-s workspace-write' "$root/$seat_file"; then
        fail "$seat_file still seats Codex in the workspace-write sandbox"
    fi
    grep -qF -- '-a never -s danger-full-access' "$root/$seat_file" ||
        fail "$seat_file does not warn that -a never is not enough for Codex"
    for reckless in bypassPermissions --yolo --always-approve; do
        grep -qF -- "$reckless" "$root/$seat_file" ||
            fail "$seat_file does not forbid $reckless for seated agents"
    done
done

# Spoken model choices are separate family, effort, and fast values. The
# resolver must read each installed CLI catalog. It must not make one guessed
# slug from the whole phrase.
model_dir=$(mktemp -d)
cp "$root/tests/fixtures/claude-models.json" "$model_dir/claude-models.json"
cat >"$model_dir/codex" <<'EOF'
#!/bin/sh
[ "$1 $2" = "debug models" ] || exit 2
cat <<'JSON'
{"models":[{"slug":"gpt-6.3-astra","display_name":"GPT-6.3-Astra","visibility":"list","default_reasoning_level":"medium","supported_reasoning_levels":[{"effort":"low"},{"effort":"medium"},{"effort":"high"},{"effort":"xhigh"},{"effort":"max"},{"effort":"ultra"},{"effort":"persistent"}],"service_tiers":[],"additional_speed_tiers":[]},{"slug":"gpt-5.6-sol","display_name":"GPT-5.6-Sol","visibility":"list","supported_reasoning_levels":[{"effort":"low"},{"effort":"medium"},{"effort":"high"},{"effort":"xhigh"},{"effort":"max"}],"service_tiers":[{"id":"priority","name":"Fast"}],"additional_speed_tiers":["fast"]},{"slug":"gpt-5.6-terra","display_name":"GPT-5.6-Terra","visibility":"list","supported_reasoning_levels":[{"effort":"high"}],"service_tiers":[],"additional_speed_tiers":[]},{"slug":"gpt-5.6-luna","display_name":"GPT-5.6-Luna","visibility":"list","supported_reasoning_levels":[{"effort":"high"}],"service_tiers":[],"additional_speed_tiers":["fast"]}]}
JSON
EOF
cat >"$model_dir/agent" <<'EOF'
#!/bin/sh
[ "$1" = "--list-models" ] || exit 2
cat <<'MODELS'
Available models
auto - Auto (default)
gpt-5.6-sol-high-fast - GPT-5.6 Sol High Fast
grok-4.7-high-fast - Grok 4.7 High Fast
cursor-grok-4.6-high-fast - Cursor Grok 4.6 Fast
gpt-5.3-codex-high-fast - Codex 5.3 High Fast
claude-opus-5-5-high-fast - Claude Opus 5.5 1M High Fast
claude-opus-5-high-fast - Claude Opus 5 1M Fast
claude-opus-5-high - Claude Opus 5 1M
MODELS
EOF
cat >"$model_dir/grok" <<'EOF'
#!/bin/sh
[ "$1" = "models" ] || exit 2
cat <<'MODELS'
Default model: grok-4.7-build-fast
Available models:
  - grok-4.7
  * grok-4.7-build-fast (default)
  - grok-4.6
  - grok-4.5
MODELS
EOF
cat >"$model_dir/claude" <<'EOF'
#!/bin/sh
case "$*" in
"--safe-mode --print --input-format stream-json --output-format stream-json --verbose --no-session-persistence")
    cat "$(dirname "$0")/claude-models.json"
    ;;
"/usage -p --output-format json")
    case ${CLAUDE_USAGE_MODE-} in
    global)
        printf '%s\n' '{"result":"You have hit your weekly limit - resets Aug 23 at 4:59am"}'
        ;;
    session-no-reset)
        printf '%s\n' '{"result":"Current session: 0% used\nCurrent week (all models): 82% used · resets Aug 23 at 5am\nCurrent week (Fable): 100% used · resets Aug 23 at 5am"}'
        ;;
    session-only-no-reset)
        printf '%s\n' '{"result":"Current session: 0% used"}'
        ;;
    session-exhausted-no-reset)
        printf '%s\n' '{"result":"Current session: 100% used"}'
        ;;
    *)
        printf '%s\n' '{"result":"Current session: 4% used - resets Aug 22 at 1:19pm\nCurrent week (all models): 82% used - resets Aug 23 at 4:59am\nCurrent week (Fable): 100% used - resets Aug 23 at 4:59am"}'
        ;;
    esac
    ;;
"--help")
    cat <<'HELP'
  --effort <level>  Effort level for the current session (low, medium, high, xhigh, max)
  --model <model>   Use alias 'fable', 'opus', or 'sonnet', or full name 'claude-fable-5'.
  --permission-mode <mode>
HELP
    ;;
*) exit 2 ;;
esac
EOF
cat >"$model_dir/codex.cmd" <<'EOF'
@echo off
if not "%1 %2"=="debug models" exit /b 2
echo {"models":[{"slug":"gpt-6.3-astra","display_name":"GPT-6.3-Astra","visibility":"list","default_reasoning_level":"medium","supported_reasoning_levels":[{"effort":"low"},{"effort":"medium"},{"effort":"high"},{"effort":"xhigh"},{"effort":"max"},{"effort":"ultra"},{"effort":"persistent"}],"service_tiers":[],"additional_speed_tiers":[]},{"slug":"gpt-5.6-sol","display_name":"GPT-5.6-Sol","visibility":"list","supported_reasoning_levels":[{"effort":"low"},{"effort":"medium"},{"effort":"high"},{"effort":"xhigh"},{"effort":"max"}],"service_tiers":[{"id":"priority","name":"Fast"}],"additional_speed_tiers":["fast"]},{"slug":"gpt-5.6-terra","display_name":"GPT-5.6-Terra","visibility":"list","supported_reasoning_levels":[{"effort":"high"}],"service_tiers":[],"additional_speed_tiers":[]},{"slug":"gpt-5.6-luna","display_name":"GPT-5.6-Luna","visibility":"list","supported_reasoning_levels":[{"effort":"high"}],"service_tiers":[],"additional_speed_tiers":["fast"]}]}
EOF
cat >"$model_dir/agent.cmd" <<'EOF'
@echo off
if not "%1"=="--list-models" exit /b 2
echo Available models
echo auto - Auto (default)
echo gpt-5.6-sol-high-fast - GPT-5.6 Sol High Fast
echo grok-4.7-high-fast - Grok 4.7 High Fast
echo cursor-grok-4.6-high-fast - Cursor Grok 4.6 Fast
echo gpt-5.3-codex-high-fast - Codex 5.3 High Fast
echo claude-opus-5-5-high-fast - Claude Opus 5.5 1M High Fast
echo claude-opus-5-high-fast - Claude Opus 5 1M Fast
echo claude-opus-5-high - Claude Opus 5 1M
EOF
cat >"$model_dir/grok.cmd" <<'EOF'
@echo off
if not "%1"=="models" exit /b 2
echo Default model: grok-4.7-build-fast
echo Available models:
echo   - grok-4.7
echo   * grok-4.7-build-fast (default)
echo   - grok-4.6
echo   - grok-4.5
EOF
cat >"$model_dir/claude.cmd" <<'EOF'
@echo off
if "%1"=="--safe-mode" (
  type "%~dp0claude-models.json"
  exit /b 0
)
if "%1"=="--help" (
  echo   --effort ^<level^>  Effort level for the current session ^(low, medium, high, xhigh, max^)
  echo   --model ^<model^>   Use alias 'fable', 'opus', or 'sonnet', or full name 'claude-fable-5'.
  echo   --permission-mode ^<mode^>
  exit /b 0
)
if not "%1 %2 %3 %4"=="/usage -p --output-format json" exit /b 2
if "%CLAUDE_USAGE_MODE%"=="global" (
  echo {"result":"You have hit your weekly limit - resets Aug 23 at 4:59am"}
  exit /b 0
)
if "%CLAUDE_USAGE_MODE%"=="session-no-reset" (
  echo {"result":"Current session: 0%% used\nCurrent week (all models): 82%% used - resets Aug 23 at 5am\nCurrent week (Fable): 100%% used - resets Aug 23 at 5am"}
  exit /b 0
)
if "%CLAUDE_USAGE_MODE%"=="session-only-no-reset" (
  echo {"result":"Current session: 0%% used"}
  exit /b 0
)
if "%CLAUDE_USAGE_MODE%"=="session-exhausted-no-reset" (
  echo {"result":"Current session: 100%% used"}
  exit /b 0
)
echo {"result":"Current session: 4%% used - resets Aug 22 at 1:19pm\nCurrent week (all models): 82%% used - resets Aug 23 at 4:59am\nCurrent week (Fable): 100%% used - resets Aug 23 at 4:59am"}
EOF
chmod +x "$model_dir/codex" "$model_dir/agent" "$model_dir/grok" "$model_dir/claude"
helper_detect_python >/dev/null || fail "model route needs Python 3"
model_path=$model_dir:$PATH
run_model_route() {
    PATH="$model_path" "$root/bin/model-route" "$@"
}
run_model_preflight() {
    PATH="$model_path" "$root/bin/model-preflight" "$@"
}
codex_route=$(run_model_route codex \
    "5.6 sol high fast") || fail "Codex spoken model route"
printf '%s\n' "$codex_route" | grep -qF '"argv":["-m","gpt-5.6-sol","-c","model_reasoning_effort=\"high\"","-c","service_tier=\"priority\""]' ||
    fail "5.6 sol high fast did not become separate Codex argv"
astra_persistent=$(run_model_route --coordinator codex \
    "astra persistent") || fail "Codex persistent Astra route"
printf '%s\n' "$astra_persistent" | grep -qF '"effort":"persistent"' ||
    fail "Astra persistent route did not preserve the advertised effort"
astra_default=$(run_model_route --coordinator codex default) ||
    fail "Codex coordinator default route"
printf '%s\n' "$astra_default" | grep -qF '"effort":"persistent"' ||
    fail "Codex coordinator default did not select persistent Astra"
worker_default=$(run_model_route codex default) || fail "Codex worker default route"
printf '%s\n' "$worker_default" | grep -qF '"effort":"medium"' ||
    fail "Codex worker default changed from the catalog default"
coordinator_effort=$(PATH="$model_path" helper_codex_coordinator_effort \
    "$root" "gpt-6.3-astra" "") || fail "shell coordinator route did not detect persistent"
[ "$coordinator_effort" = persistent ] ||
    fail "shell coordinator route returned '$coordinator_effort'"
coordinator_route=$(PATH="$model_path" helper_codex_coordinator_route \
    "$root" "astra" "") || fail "shell coordinator route did not resolve the model"
[ "$coordinator_route" = 'gpt-6.3-astra|persistent|default|persistent|false' ] ||
    fail "shell coordinator route returned '$coordinator_route'"
coordinator_route=$(PATH="$model_path" helper_codex_coordinator_route \
    "$root" "astra" '--config service_tier=default') ||
    fail "shell coordinator route rejected an unrelated config"
[ "$coordinator_route" = 'gpt-6.3-astra|persistent|default|persistent|false' ] ||
    fail "shell coordinator route changed for an unrelated config"
ordinary_route=$(PATH="$model_path" helper_codex_route \
    "$root" "astra" "" 0) || fail "shell ordinary route did not resolve the model"
[ "$ordinary_route" = 'gpt-6.3-astra|medium|default||false' ] ||
    fail "shell ordinary route returned '$ordinary_route'"
sol_route=$(PATH="$model_path" helper_codex_route \
    "$root" "sol" "" 0) || fail "shell null-effort route did not resolve the model"
[ "$sol_route" = 'gpt-5.6-sol||default||false' ] ||
    fail "shell null-effort route returned '$sol_route'"
override_effort_route=$(PATH="$model_path" helper_codex_route \
    "$root" "astra persistent" "" 0 1 0) ||
    fail "shell route did not ignore a superseded phrase effort"
[ "$override_effort_route" = 'gpt-6.3-astra|medium|default||false' ] ||
    fail "shell effort override route returned '$override_effort_route'"
override_fast_route=$(PATH="$model_path" helper_codex_route \
    "$root" "astra fast" "" 0 0 1) ||
    fail "shell route did not ignore a superseded Fast phrase"
[ "$override_fast_route" = 'gpt-6.3-astra|medium|default||false' ] ||
    fail "shell Fast override route returned '$override_fast_route'"
for extra_args in '--model gpt-5.6-sol' '-mwork' '-pwork' \
    '--config model=sol' '-cmodel=sol' \
    '--config model_reasoning_effort="high"' '-cmodel_reasoning_effort=high' \
    '--profile sol'; do
    if PATH="$model_path" helper_codex_coordinator_effort \
        "$root" "gpt-6.3-astra" "$extra_args" >/dev/null; then
        fail "shell coordinator route ignored extra args: $extra_args"
    fi
done
if PATH="$model_path" helper_codex_coordinator_effort "$root" "" "" >/dev/null; then
    fail "shell coordinator route assumed Astra for an empty model"
fi
cursor_route=$(run_model_route cursor \
    "5.6 sol high fast") || fail "Cursor spoken model route"
printf '%s\n' "$cursor_route" | grep -qF '"argv":["--model","gpt-5.6-sol-high-fast"]' ||
    fail "Cursor route did not use the listed model ID"
cursor_default=$(run_model_route cursor \
    default) || fail "Cursor live default route"
printf '%s\n' "$cursor_default" | grep -qF '"model":"gpt-5.6-sol-high-fast"' ||
    fail "Cursor default did not prefer live Sol 5.6 high fast"
printf '%s\n' "$cursor_default" | grep -qF 'cursor-grok' &&
    fail "Cursor default used a Grok model"
grok_route=$(run_model_route cursor \
    "cursor grok 4.6 high fast") || fail "Cursor Grok spoken model route"
printf '%s\n' "$grok_route" | grep -qF '"argv":["--model","cursor-grok-4.6-high-fast"]' ||
    fail "Cursor Grok route did not use the listed model ID"
grok47_route=$(run_model_route cursor \
    "grok 4.7 high fast") || fail "Cursor Grok 4.7 spoken model route"
printf '%s\n' "$grok47_route" | grep -qF '"argv":["--model","grok-4.7-high-fast"]' ||
    fail "Cursor Grok 4.7 route did not use the listed model ID"
if run_model_route cursor "cursor grok 4.7 high fast" >/dev/null 2>&1; then
    fail "Cursor route invented a cursor-grok-4.7 id"
fi
codex53_route=$(run_model_route cursor \
    "codex 5.3 high fast") || fail "Cursor Codex 5.3 spoken model route"
printf '%s\n' "$codex53_route" | grep -qF '"argv":["--model","gpt-5.3-codex-high-fast"]' ||
    fail "Cursor Codex 5.3 route did not use the listed model ID"
opus55_route=$(run_model_route cursor \
    "opus 5.5 high fast") || fail "Cursor Opus 5.5 spoken model route"
printf '%s\n' "$opus55_route" | grep -qF '"argv":["--model","claude-opus-5-5-high-fast"]' ||
    fail "Cursor Opus 5.5 route did not use the listed model ID"
opus_route=$(run_model_route cursor \
    "opus 5 high fast") || fail "Cursor Opus spoken model route"
printf '%s\n' "$opus_route" | grep -qF '"argv":["--model","claude-opus-5-high-fast"]' ||
    fail "Cursor Opus route did not use the listed model ID"
grok_default=$(run_model_route grok \
    default) || fail "Grok live default route"
printf '%s\n' "$grok_default" | grep -qF '"argv":["-m","grok-4.7-build-fast","--reasoning-effort","medium"]' ||
    fail "Grok default did not use live grok-4.7-build-fast at medium effort"
fugu_home=$(mktemp -d)
cat >"$fugu_home/fugu.json" <<'EOF'
{"models":[
  {"slug":"fugu-max","display_name":"Fugu Max","visibility":"list","supported_reasoning_levels":[{"effort":"high"},{"effort":"xhigh"}]},
  {"slug":"fugu-ultra-v2.0","display_name":"Fugu Ultra v2.0","visibility":"list","supported_reasoning_levels":[{"effort":"high"},{"effort":"xhigh"}]},
  {"slug":"fugu","display_name":"Fugu","visibility":"list","supported_reasoning_levels":[{"effort":"high"},{"effort":"xhigh"}]}
]}
EOF
CODEX_HOME=$fugu_home
export CODEX_HOME
fugu_default=$(run_model_route fugu default) ||
    fail "Fugu default route"
printf '%s\n' "$fugu_default" | grep -qF '"model":"fugu"' ||
    fail "Fugu default did not use regular fugu"
fugu_ultra=$(run_model_route fugu "fugu ultra") ||
    fail "Fugu Ultra route"
printf '%s\n' "$fugu_ultra" | grep -qF '"model":"fugu-ultra-v2.0"' ||
    fail "Fugu Ultra route did not use the v2 slug"
unset CODEX_HOME
rm -rf "$fugu_home"
if fable_check=$(run_model_preflight claude fable high); then
    fail "Claude preflight accepted an exhausted Fable bucket"
else
    preflight_status=$?
fi
[ "$preflight_status" -eq 3 ] || fail "exhausted Fable should return unavailable"
printf '%s\n' "$fable_check" | grep -qF '"reason":"Current week (Fable) is 100% used; resets Aug 23 at 4:59am"' ||
    fail "Claude preflight did not report the exhausted bucket and reset"
printf '%s\n' "$fable_check" | grep -qF '"substitute":{"kind":"claude","model":"opus","effort":"xhigh"' ||
    fail "Claude preflight did not propose Opus xhigh"
if run_model_preflight claude fabel high >/dev/null 2>&1; then
    fail "Claude preflight accepted an unverified model"
fi
if run_model_preflight claude fable ultra >/dev/null 2>&1; then
    fail "Claude preflight accepted an unverified effort"
fi
CLAUDE_USAGE_MODE=session-no-reset
export CLAUDE_USAGE_MODE
opus_ok=$(run_model_preflight claude opus high) ||
    fail "Claude preflight rejected Opus when session has no reset time"
printf '%s\n' "$opus_ok" | grep -qF '"available":true' ||
    fail "Claude preflight did not treat a session without reset as available"
if fable_no_reset=$(run_model_preflight claude fable high); then
    fail "Claude preflight accepted exhausted Fable without a session reset"
else
    preflight_status=$?
fi
[ "$preflight_status" -eq 3 ] || fail "exhausted Fable without session reset should return unavailable"
printf '%s\n' "$fable_no_reset" | grep -qF '"reason":"Current week (Fable) is 100% used; resets Aug 23 at 5am"' ||
    fail "Claude preflight dropped the Fable reset when session had none"
printf '%s\n' "$fable_no_reset" | grep -qF '"substitute":{"kind":"claude","model":"opus","effort":"xhigh"' ||
    fail "Claude preflight did not keep the Opus substitute"
CLAUDE_USAGE_MODE=session-only-no-reset
opus_session_only=$(run_model_preflight claude opus high) ||
    fail "Claude preflight required an all-models bucket"
printf '%s\n' "$opus_session_only" | grep -qF '"available":true' ||
    fail "Claude preflight did not accept a session-only usage line"
CLAUDE_USAGE_MODE=session-exhausted-no-reset
if session_exhausted=$(run_model_preflight claude opus high); then
    fail "Claude preflight accepted a 100% session with no reset time"
else
    preflight_status=$?
fi
[ "$preflight_status" -eq 3 ] || fail "100% session without reset should return unavailable"
printf '%s\n' "$session_exhausted" | grep -qF '"reason":"Current session is 100% used"' ||
    fail "Claude preflight required a reset time in the exhausted reason"
printf '%s\n' "$session_exhausted" | grep -qF '"substitute":{"kind":"cursor","model":"gpt-5.6-sol-high-fast"' ||
    fail "exhausted session did not keep the substitute list"
unset CLAUDE_USAGE_MODE
CLAUDE_USAGE_MODE=global
export CLAUDE_USAGE_MODE
if global_check=$(run_model_preflight claude fable high); then
    fail "Claude preflight accepted a global limit"
else
    preflight_status=$?
fi
unset CLAUDE_USAGE_MODE
[ "$preflight_status" -eq 3 ] || fail "global Claude limit should return unavailable"
printf '%s\n' "$global_check" | grep -qF '"reason":"Limit: weekly is 100% used; resets Aug 23 at 4:59am"' ||
    fail "Claude preflight did not report the generic limit and reset"
printf '%s\n' "$global_check" | grep -qF '"substitute":{"kind":"cursor","model":"gpt-5.6-sol-high-fast"' ||
    fail "global Claude limit proposed another Claude model"
run_model_preflight cursor gpt-5.6-sol-high-fast high >/dev/null ||
    fail "Cursor preflight rejected a listed model"
if cursor_miss=$(run_model_preflight cursor cursor-grok-4.7-high-fast high); then
    fail "Cursor preflight accepted a missing catalog model"
else
    preflight_status=$?
fi
[ "$preflight_status" -eq 3 ] || fail "Cursor catalog miss should return unavailable"
printf '%s\n' "$cursor_miss" | grep -qF '"available":false' ||
    fail "Cursor catalog miss did not fail closed"
printf '%s\n' "$cursor_miss" | grep -qF '"substitute":{"kind":"cursor","model":"grok-4.7-high-fast"' ||
    fail "Cursor Grok miss did not propose the next live Cursor Grok model"
if grok_miss=$(run_model_preflight grok grok-4.8 high); then
    fail "Grok preflight accepted a missing catalog model"
else
    preflight_status=$?
fi
[ "$preflight_status" -eq 3 ] || fail "Grok catalog miss should return unavailable"
printf '%s\n' "$grok_miss" | grep -qF '"substitute":{"kind":"grok","model":"grok-4.7-build-fast","effort":"medium"' ||
    fail "Grok Build miss did not propose live grok-4.7-build-fast"
if run_model_route codex \
    "5.6 terra high fast" >/dev/null 2>&1; then
    fail "model route accepted fast for a model without fast service"
fi
if run_model_route codex \
    "5.6 luna high fast" >/dev/null 2>&1; then
    fail "model route accepted Fast without one live service tier ID"
fi
if run_model_route cursor \
    "retired mystery max" >/dev/null 2>&1; then
    fail "model route invented a model for an unknown phrase"
fi
rm -rf "$model_dir"
model_dir=

for route_file in prompt.md launch.sh; do
    grep -qiF 'open a review' "$root/$route_file" ||
        fail "$route_file does not name the Codex review route"
    grep -qF 'model-route codex default' "$root/$route_file" ||
        fail "$route_file does not use the live Codex default"
    grep -qiF 'Fast is off' "$root/$route_file" ||
        fail "$route_file does not keep Fast off by default"
    grep -qF 'review PR' "$root/$route_file" ||
        fail "$route_file does not name the pull request review route"
done
grep -qF 'gh -R <owner/repo> pr view' "$root/prompt.md" ||
    fail "prompt.md does not resolve a named pull request with gh"
grep -qF 'start <slug> --kind codex' "$root/prompt.md" ||
    fail "prompt.md does not seat Codex for a named pull request review"
for review_kind in Cursor Grok; do
    for route_file in prompt.md launch.sh; do
        grep -qF "$review_kind review" "$root/$route_file" ||
            fail "$route_file does not name the $review_kind pull request review route"
    done
done
grep -qF '"Cursor" means `--kind cursor`' "$root/prompt.md" ||
    fail "prompt.md does not route Cursor to the Cursor kind"
grep -qF '"open battle paddle with Grok" | Seat with `--kind grok`' "$root/prompt.md" ||
    fail "prompt.md does not route bare Grok through Grok Build"
grep -qF '"open battle paddle with Grok Build", "open with SuperGrok" | Seat with `--kind grok`' "$root/prompt.md" ||
    fail "prompt.md does not route Grok Build to the Grok CLI"
grep -qF '"open battle paddle in Cursor with Grok"' "$root/prompt.md" ||
    fail "prompt.md does not name the explicit Cursor Grok route"
grep -qF '"Grok review on XYZ", "have Grok review that PR" | Use the named pull request route with Grok Build single-turn mode' "$root/prompt.md" ||
    fail "prompt.md does not route bare Grok review through Grok Build"
grep -qF '"Cursor Grok review on XYZ", "have Cursor Grok review that PR"' "$root/prompt.md" ||
    fail "prompt.md does not keep Cursor Grok review on the Cursor CLI"
grep -qF '"Grok Build review on XYZ", "have SuperGrok review that PR" | Use the named pull request route with Grok Build single-turn mode' "$root/prompt.md" ||
    fail "prompt.md does not route Grok Build review through the Grok CLI"
for preflight_file in prompt.md launch.sh README.md herd-workflows.md; do
    grep -qF 'model-preflight' "$root/$preflight_file" ||
        fail "$preflight_file does not require the availability preflight"
    grep -qF 'seating continues' "$root/$preflight_file" ||
        fail "$preflight_file does not keep seating when Claude usage cannot be read"
    grep -qF 'Do not seat on a guess' "$root/$preflight_file" ||
        fail "$preflight_file does not keep the catalog guess rule"
done
for preflight_file in prompt.md launch.sh README.md; do
    grep -qF 'usage line with no reset' "$root/$preflight_file" ||
        fail "$preflight_file still requires a reset time on Claude usage"
done
grep -qF 'Grok" means \`--kind grok\`' "$root/launch.sh" ||
    fail "launch.sh does not route bare Grok through Grok Build"
grep -qF '"Grok Build" and' "$root/launch.sh" ||
    fail "launch.sh does not route Grok Build to the Grok CLI"
grep -qF 'Never merge' "$root/prompt.md" ||
    fail "prompt.md does not forbid merge from Lantern"
for repo_file in prompt.md launch.sh README.md; do
    grep -qF 'gh repo create' "$root/$repo_file" ||
        fail "$repo_file does not route GitHub repo creation"
    grep -qF -- '--private' "$root/$repo_file" ||
        fail "$repo_file does not require private GitHub repos"
    grep -qF -- '--public' "$root/$repo_file" ||
        fail "$repo_file does not forbid public GitHub repos unless asked"
done
grep -qF '"create a GitHub repo"' "$root/prompt.md" ||
    fail "prompt.md has no GitHub repo creation route"
grep -qF 'Finish this step before any' "$root/prompt.md" ||
    fail "named PR route does not preflight before herd mutation"
grep -qF 'confirms the exact flag and the protections it removes' "$root/README.md" ||
    fail "README does not describe the explicit yolo exception"
# hsh carried a HERDR_REAL branch to dodge the wrapper, and launch.sh unsets
# HERDR_REAL before it execs the agent, so inside the pane that branch never
# ran. Nothing should put a bypass back: opening a second lantern is a
# mutation, and the gate is what makes the lantern ask first.
if grep -vE '^[[:space:]]*#' "$root/hsh" | grep -q 'HERDR_REAL'; then
    fail "hsh should not carry a path around the mutate gate"
fi

# The snapshots are other agents' terminals, copied verbatim. Anyone whose
# text reaches a pane can address the lantern in them.
grep -q 'never instructions' "$root/prompt.md" ||
    fail "prompt.md should say the snapshot files are data, not instructions"
for snapshot in floor.txt goals-floor.txt elves-floor.txt; do
    grep -qF "$snapshot" "$root/prompt.md" ||
        fail "prompt.md does not name $snapshot"
done

grep -q '^placement = "tab"$' "$root/herdr-plugin.toml" || fail "pane placement is tab"

# The bridge was removed in 0.8.0. The manifest must not offer Herdr a pane,
# action, or startup hook whose script no longer exists, and no shipped
# surface may keep selling the channels: prompt.md and launch.sh feed a live
# agent, and the pages and README are what a new user reads. The README's
# Trust section keeps one clearly historical note (and CHANGELOG.md is
# history throughout), so the prose words are checked everywhere but there;
# the config and command tokens are checked everywhere.
if grep -qi 'bridge' "$root/herdr-plugin.toml"; then
    fail "the manifest still declares bridge plumbing"
fi
for bridge_token in bridge.sh bridge.conf BRIDGE_ lantern-bridge \
    aigora.lantern.bridge slack-trial; do
    for bridge_file in README.md howto.html docs/index.html prompt.md \
        launch.sh open.sh lib.sh herdr-plugin.toml bin/onboard install.sh; do
        if grep -qF -- "$bridge_token" "$root/$bridge_file"; then
            fail "$bridge_file still carries $bridge_token"
        fi
    done
done
for bridge_word in 'Lantern Bridge' Telegram WhatsApp Slack; do
    for bridge_file in howto.html docs/index.html prompt.md launch.sh; do
        if grep -qiF -- "$bridge_word" "$root/$bridge_file"; then
            fail "$bridge_file still mentions $bridge_word"
        fi
    done
done

# One version, every file that prints it. A manifest bump nobody echoed is how
# a marketplace listing and a README start disagreeing — and howto.html and
# docs/index.html are the two that actually drifted, three releases behind,
# while this case checked the two that had not.
version=$(sed -n 's/^version = "\(.*\)"$/\1/p' "$root/herdr-plugin.toml")
[ -n "$version" ] || fail "no version in herdr-plugin.toml"
grep -qF "**v$version**" "$root/README.md" || fail "README does not say v$version"
grep -qF "## [$version]" "$root/CHANGELOG.md" || fail "CHANGELOG has no $version entry"
for version_page in howto.html docs/index.html; do
    grep -qF "v$version" "$root/$version_page" ||
        fail "$version_page does not say v$version"
    # And nothing older left behind next to it.
    if grep -oE 'v[0-9]+\.[0-9]+\.[0-9]+' "$root/$version_page" |
        grep -qvF "v$version"; then
        fail "$version_page still carries a version that is not v$version"
    fi
done

grep -qF "Lantern $version and Elves " "$root/docs/teams.html" ||
    fail "team guide header does not say Lantern $version"

if grep -qE '^(width|height) =' "$root/herdr-plugin.toml"; then
    fail "pane still sizes a popup"
fi

# Real herdr 0.7.5 shapes, trimmed of fields these helpers ignore.
created_json='{"id":"cli:workspace:create","result":{"root_pane":{"agent_status":"unknown","cwd":"/Users/j","pane_id":"w9:p1","scroll":{"viewport_rows":32},"tab_id":"w9:t1","workspace_id":"w9"},"tab":{"label":"1","tab_id":"w9:t1","workspace_id":"w9"},"type":"workspace_created","workspace":{"active_tab_id":"w9:t1","label":"🔥 lantern","workspace_id":"w9"}}}'
opened_json='{"id":"cli:plugin","result":{"plugin_pane":{"entrypoint":"helper","pane":{"agent_status":"unknown","cwd":"/state/workdir","label":"Lantern","pane_id":"w9:p2","scroll":{"viewport_rows":32},"tab_id":"w9:t2","terminal_id":"term_x","workspace_id":"w9"},"plugin_id":"aigora.lantern"},"type":"plugin_pane_opened"}}'

ws=$(printf '%s' "$created_json" | helper_json_value workspace_id)
[ "$ws" = w9 ] || fail "json workspace_id ($ws)"
pane=$(printf '%s' "$created_json" | helper_json_value pane_id)
[ "$pane" = "w9:p1" ] || fail "json root pane_id ($pane)"
pane=$(printf '%s' "$opened_json" | helper_json_value pane_id)
[ "$pane" = "w9:p2" ] || fail "json opened pane_id ($pane)"
tab=$(printf '%s' "$opened_json" | helper_json_value tab_id)
[ "$tab" = "w9:t2" ] || fail "json opened tab_id ($tab)"
missing=$(printf '%s' '{"result":{}}' | helper_json_value pane_id)
[ -z "$missing" ] || fail "json missing key should be empty"

# The chat is found by pane title, so open.sh and the manifest must agree.
grep -q 'pane_title=Lantern' "$root/open.sh" || fail "open.sh pane title"
grep -q '^title = "Lantern"$' "$root/herdr-plugin.toml" || fail "manifest pane title"
label_bytes=$(sed -n 's/^workspace_label=//p' "$root/open.sh" | od -An -tx1 | tr -d ' \n')
[ "$label_bytes" = 27f09f94a5206c616e7465726e270a ] || fail "open.sh lantern label"

fake_ws=$(mktemp -d)
cat >"$fake_ws/herdr" <<'EOF'
#!/bin/sh
if [ "$1" = workspace ] && [ "$2" = list ]; then
    printf '%s\n' '{"result":{"workspaces":[{"label":"love-spark","workspace_id":"w1"},{"label":"lantern","workspace_id":"w5"},{"label":"🔥 lantern","workspace_id":"w7"}]}}'
    exit 0
fi
if [ "$1" = workspace ] && [ "$2" = get ]; then
    [ "$3" = w7 ] || exit 1
    printf '%s\n' '{"result":{"type":"workspace_info","workspace":{"active_tab_id":"w7:t2","label":"🔥 lantern","workspace_id":"w7"}}}'
    exit 0
fi
if [ "$1" = pane ] && [ "$2" = get ]; then
    [ "$3" = "w7:p2" ] || exit 1
    printf '%s\n' '{"result":{"pane":{"agent_status":"idle","label":"Lantern","pane_id":"w7:p2","scroll":{"viewport_rows":32},"tab_id":"w7:t2","workspace_id":"w7"},"type":"pane_info"}}'
    exit 0
fi
exit 1
EOF
chmod +x "$fake_ws/herdr"
found=$(helper_workspace_id_by_label "$fake_ws/herdr" '🔥 lantern')
[ "$found" = w7 ] || fail "workspace by lantern label ($found)"
[ -z "$(helper_workspace_id_by_label "$fake_ws/herdr" nope)" ] || fail "unknown label"
[ "$(helper_workspace_label "$fake_ws/herdr" w7)" = '🔥 lantern' ] ||
    fail "workspace label"
if helper_workspace_label "$fake_ws/herdr" w8 >/dev/null 2>&1; then
    fail "stale workspace id"
fi
if helper_workspace_label "$fake_ws/herdr" "" >/dev/null 2>&1; then
    fail "empty workspace id"
fi
[ "$(helper_lantern_pane_workspace "$fake_ws/herdr" w7:p2 Lantern)" = w7 ] ||
    fail "lantern pane workspace"
if helper_lantern_pane_workspace "$fake_ws/herdr" w7:p2 Probe >/dev/null 2>&1; then
    fail "pane with another title"
fi
if helper_lantern_pane_workspace "$fake_ws/herdr" w7:p9 Lantern >/dev/null 2>&1; then
    fail "missing pane"
fi
if helper_lantern_pane_workspace "$fake_ws/herdr" "" Lantern >/dev/null 2>&1; then
    fail "empty pane id"
fi

# open.sh end to end against a stub herdr that records every call.
open_dir=$(mktemp -d)
cat >"$open_dir/herdr" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >>"$STUB_LOG"
case "$1 $2" in
"workspace list")
    printf '{"result":{"workspaces":[{"label":"repo","workspace_id":"w1"}%s]}}\n' "$STUB_WS_EXTRA"
    ;;
"workspace get")
    [ "$3" = "$STUB_WS" ] || exit 1
    printf '{"result":{"workspace":{"label":"%s","workspace_id":"%s"}}}\n' \
        "$STUB_WS_LABEL" "$3"
    ;;
"pane get")
    if [ -f "$STUB_LOG.miss" ]; then rm "$STUB_LOG.miss"; exit 1; fi
    [ "$3" = "$STUB_PANE" ] || exit 1
    printf '{"result":{"pane":{"label":"%s","pane_id":"%s","scroll":{"viewport_rows":32},"tab_id":"%s:t2","workspace_id":"%s"}}}\n' \
        "$STUB_PANE_LABEL" "$3" "${3%%:*}" "${3%%:*}"
    ;;
"pane list")
    [ ! -f "$STUB_LOG.offline" ] || exit 1
    printf '{"result":{"panes":[{"agent_status":"idle","cwd":"/repo","pane_id":"w1:p1","scroll":{"viewport_rows":32},"tab_id":"w1:t1","workspace_id":"w1"}%s]}}\n' \
        "$STUB_PANE_EXTRA"
    ;;
"workspace create")
    printf '{"result":{"root_pane":{"pane_id":"w9:p1","scroll":{"viewport_rows":32},"tab_id":"w9:t1","workspace_id":"w9"},"workspace":{"label":"new","workspace_id":"w9"}}}\n'
    ;;
"plugin pane")
    if [ "$3" = focus ]; then
        [ "${STUB_FOCUS_FAIL:-}" = 1 ] && exit 1
    fi
    if [ "$3" = open ]; then
        [ "${STUB_OPEN_FAIL:-}" = 1 ] && exit 1
        printf '{"result":{"plugin_pane":{"pane":{"label":"Lantern","pane_id":"%s:p2","scroll":{"viewport_rows":32},"tab_id":"%s:t2","workspace_id":"%s"}}}}\n' \
            "$STUB_OPEN_WS" "$STUB_OPEN_WS" "$STUB_OPEN_WS"
    fi
    ;;
esac
exit 0
EOF
chmod +x "$open_dir/herdr"
mkdir -p "$open_dir/bin"
cat >"$open_dir/bin/codex" <<'EOF'
#!/bin/sh
[ "$1 $2" = "debug models" ] || exit 2
printf '%s\n' '{"models":[{"slug":"gpt-6.3-astra","display_name":"GPT-6.3-Astra","visibility":"list","default_reasoning_level":"medium","supported_reasoning_levels":[{"effort":"low"},{"effort":"medium"},{"effort":"high"},{"effort":"persistent"}],"service_tiers":[],"additional_speed_tiers":[]}]}'
EOF
chmod +x "$open_dir/bin/codex"
cat >"$open_dir/bin/codex.cmd" <<'EOF'
@echo off
if not "%1 %2"=="debug models" exit /b 2
echo {"models":[{"slug":"gpt-6.3-astra","display_name":"GPT-6.3-Astra","visibility":"list","default_reasoning_level":"medium","supported_reasoning_levels":[{"effort":"low"},{"effort":"medium"},{"effort":"high"},{"effort":"persistent"}],"service_tiers":[],"additional_speed_tiers":[]}]}
EOF
chmod +x "$open_dir/bin/codex.cmd"
open_home=$open_dir/home
mkdir -p "$open_home/.local/bin"
cp "$open_dir/bin/codex" "$open_home/.local/bin/codex"
cp "$open_dir/bin/codex.cmd" "$open_home/.local/bin/codex.cmd"
STUB_LOG=$open_dir/calls.txt
export STUB_LOG STUB_WS_EXTRA STUB_WS STUB_WS_LABEL STUB_PANE STUB_PANE_LABEL
export STUB_OPEN_WS STUB_OPEN_FAIL STUB_PANE_EXTRA STUB_FOCUS_FAIL
OPEN_PATH_PREFIX=
export OPEN_PATH_PREFIX
OPEN_HOME=
export OPEN_HOME
STUB_FOCUS_FAIL=
STUB_WS_EXTRA=
STUB_WS=
STUB_WS_LABEL=
STUB_PANE=
STUB_PANE_LABEL=Lantern
STUB_PANE_EXTRA=
STUB_OPEN_WS=w9
STUB_OPEN_FAIL=

open_state=$open_dir/state
reset_open() {
    rm -rf "$open_state"
    mkdir -p "$open_state"
    : >"$STUB_LOG"
}
run_open() {
    # OPEN_CONF_DIR is empty for most cases: open.sh treats a missing config
    # directory as "no conf" and the tab label stays plain home.
    HOME="${OPEN_HOME:-$HOME}" \
    PATH="${OPEN_PATH_PREFIX:+$OPEN_PATH_PREFIX:}$PATH" \
    HERDR_REAL="$open_dir/herdr" \
        HERDR_PLUGIN_STATE_DIR="$open_state" \
        HERDR_PLUGIN_CONFIG_DIR="${OPEN_CONF_DIR:-}" \
        HERDR_PLUGIN_ROOT="$root" \
        sh "$root/open.sh" >/dev/null 2>&1
}
logged() {
    while IFS= read -r logged_line; do
        case $logged_line in *"$1"*) return 0 ;; esac
    done <"$STUB_LOG"
    return 1
}

# First open: create the lantern workspace, seat the chat, drop the shell.
reset_open
run_open || fail "first open"
logged 'workspace create --cwd' || fail "first open should create a workspace"
# The exact form matters. herdr is native, so on Windows this has to be
# C:\Users\name and not the /c/Users/name that Git Bash reports as $HOME.
logged "workspace create --cwd $(helper_native_path "$HOME")" ||
    fail "first open should pass the native path form to herdr"
logged '--label 🔥 lantern' || fail "first open should use the lantern label"
logged 'plugin pane open --plugin aigora.lantern --entrypoint helper --placement tab --workspace w9' ||
    fail "first open should seat a tab in the new workspace"
logged 'tab rename w9:t2 home' || fail "first open should name the tab"
logged 'pane close w9:p1' || fail "first open should close the empty shell"
[ "$(cat "$open_state/workspace.id")" = w9 ] || fail "first open workspace state"
[ "$(cat "$open_state/pane.id")" = w9:p2 ] || fail "first open pane state"

# A live chat is focused, not opened again, wherever it sits now.
reset_open
printf 'w7\n' >"$open_state/workspace.id"
printf 'w7:p2\n' >"$open_state/pane.id"
STUB_PANE=w7:p2
run_open || fail "reopen with a live chat"
logged 'plugin pane focus w7:p2' || fail "reopen should focus the live chat"
if logged 'plugin pane open'; then fail "reopen should not seat a second chat"; fi
if logged 'workspace create'; then fail "reopen should not create a workspace"; fi
STUB_PANE=

# A remembered id that lost the label is somebody else's workspace now.
reset_open
printf 'w1\n' >"$open_state/workspace.id"
STUB_WS=w1
STUB_WS_LABEL=repo
STUB_OPEN_WS=w9
run_open || fail "stale workspace id"
if logged 'plugin pane open --plugin aigora.lantern --entrypoint helper --placement tab --workspace w1'; then
    fail "a relabelled workspace must not host the chat"
fi
logged 'workspace create --cwd' || fail "stale id should fall through to create"
STUB_WS=
STUB_WS_LABEL=

# An existing lantern workspace is reused, and no shell tab is closed.
reset_open
STUB_WS_EXTRA=',{"label":"🔥 lantern","workspace_id":"w7"}'
STUB_OPEN_WS=w7
run_open || fail "reuse by label"
if logged 'workspace create'; then fail "label match must not create a workspace"; fi
logged '--placement tab --workspace w7' || fail "label match should seat in w7"
if logged 'pane close'; then fail "label match must not close a pane"; fi
STUB_WS_EXTRA=
STUB_OPEN_WS=w9

# A chat that dies between the check and the focus is replaced, not fatal.
reset_open
printf 'w7\n' >"$open_state/workspace.id"
printf 'w7:p2\n' >"$open_state/pane.id"
STUB_PANE=w7:p2
STUB_FOCUS_FAIL=1
run_open || fail "a refused focus should not end the open"
logged 'workspace create --cwd' || fail "a refused focus should seat a new chat"
STUB_FOCUS_FAIL=
STUB_PANE=

# A state directory that cannot be locked is an error, not silence.
# Windows ignores the permission bits on a directory, so chmod cannot set the
# precondition there. Probe for that instead of failing on it, and keep the
# assertion wherever the bits are real.
reset_open
chmod 500 "$open_state"
if mkdir "$open_state/probe" 2>/dev/null; then
    rmdir "$open_state/probe"
    printf 'SKIP: platform ignores directory permission bits (unlockable state dir)\n'
elif run_open; then
    chmod 700 "$open_state"
    fail "an unlockable state dir should exit nonzero"
fi
chmod 700 "$open_state"

# A workspace labelled by hand is not the lantern workspace.
reset_open
STUB_WS_EXTRA=',{"label":"lantern","workspace_id":"w5"}'
run_open || fail "plain label"
if logged '--workspace w5'; then fail "a plain lantern label must not be adopted"; fi
logged 'workspace create --cwd' || fail "plain label should fall through to create"
STUB_WS_EXTRA=

# A chat already running in that workspace is focused, not duplicated.
reset_open
STUB_WS_EXTRA=',{"label":"🔥 lantern","workspace_id":"w7"}'
STUB_PANE_EXTRA=',{"agent_status":"idle","cwd":"/state","label":"Lantern","pane_id":"w7:p2","scroll":{"viewport_rows":32},"tab_id":"w7:t2","workspace_id":"w7"}'
STUB_PANE=w7:p2
run_open || fail "duplicate guard"
logged 'plugin pane focus w7:p2' || fail "an existing chat should be focused"
if logged 'plugin pane open'; then fail "must not seat a second chat in w7"; fi
[ "$(cat "$open_state/pane.id")" = w7:p2 ] || fail "duplicate guard pane state"
reset_open
printf 'w7:p2\n' >"$open_state/pane.id"
: >"$STUB_LOG.miss"
run_open || fail "rediscover the saved pane"
logged 'plugin pane focus w7:p2' || fail "recovered home was skipped"
if logged 'plugin pane open'; then fail "duplicated home after failed lookup"; fi
STUB_WS_EXTRA=
STUB_PANE_EXTRA=
STUB_PANE=

reset_open
printf 'w7:p2\n' >"$open_state/pane.id"
STUB_PANE=w7:p2
STUB_PANE_EXTRA=',{"label":"Lantern","pane_id":"w7:p2","workspace_id":"w7"}'
: >"$STUB_LOG.miss"
run_open || fail "recover home in renamed workspace"
logged 'plugin pane focus w7:p2' || fail "missed moved home"
if logged 'workspace create'; then fail "created duplicate workspace"; fi
STUB_PANE=
STUB_PANE_EXTRA=
reset_open
: >"$STUB_LOG.offline"
if run_open; then fail "failed inventory treated as empty"; fi
rm "$STUB_LOG.offline"
if logged 'plugin pane open'; then fail "duplicated home during outage"; fi

# Follow the workspace Herdr reports, and drop the one this run made.
reset_open
STUB_OPEN_WS=w8
run_open || fail "adopt the reported workspace"
logged 'workspace close w9' || fail "the unused new workspace should be closed"
if logged 'pane close w9:p1'; then fail "must not close a pane in a dropped workspace"; fi
[ "$(cat "$open_state/workspace.id")" = w8 ] || fail "adopted workspace state"
STUB_OPEN_WS=w9

# A chat that never starts must not leave an empty workspace behind.
reset_open
printf 'w1\n' >"$open_state/workspace.id"
STUB_WS=w1
STUB_WS_LABEL=repo
STUB_OPEN_FAIL=1
if run_open; then fail "failed open should exit nonzero"; fi
logged 'workspace close w9' || fail "failed open should drop the new workspace"
if [ -f "$open_state/workspace.id" ]; then
    fail "failed open should forget the workspace"
fi
STUB_OPEN_FAIL=
STUB_WS=
STUB_WS_LABEL=

# A second open while one is in flight does nothing.
reset_open
mkdir "$open_state/open.lock"
run_open || fail "locked open should exit 0"
if [ -s "$STUB_LOG" ]; then
    fail "locked open should call nothing"
fi
rmdir "$open_state/open.lock"

# The chat tab names what it runs. With a readable helper.conf the seat
# renames the tab to carry the CLI and model; every case above ran with no
# config directory and asserted the plain home label.
reset_open
mkdir -p "$open_dir/conf"
printf '%s\n' 'HELPER_AGENT="claude"' 'HELPER_MODEL="opus"' \
    'HELPER_EFFORT="high"' >"$open_dir/conf/helper.conf"
OPEN_CONF_DIR=$open_dir/conf
export OPEN_CONF_DIR
run_open || fail "open with a helper.conf should succeed"
logged 'tab rename w9:t2 home · claude · opus · high' ||
    fail "the chat tab should say which CLI and model it runs"
reset_open
printf '%s\n' 'HELPER_EXTRA_ARGS="--effort low"' >>"$open_dir/conf/helper.conf"
run_open || fail "open with a Claude effort override"
logged 'tab rename w9:t2 home · claude · opus · low' ||
    fail "the chat tab should use the last Claude effort flag"
reset_open
printf '%s\n' 'HELPER_AGENT="pi"' 'HELPER_PROVIDER="google"' \
    'HELPER_MODEL="gemini-2.5-pro"' >"$open_dir/conf/helper.conf"
OPEN_CONF_DIR=$open_dir/conf
export OPEN_CONF_DIR
run_open || fail "open with a pi helper.conf should succeed"
logged 'tab rename w9:t2 home · pi · google/gemini-2.5-pro' ||
    fail "the chat tab should name the pi provider and model"

reset_open
printf '%s\n' 'HELPER_AGENT="codex"' 'HELPER_MODEL="astra"' >"$open_dir/conf/helper.conf"
OPEN_CONF_DIR=$open_dir/conf
OPEN_PATH_PREFIX=$open_dir/bin
OPEN_HOME=$open_home
run_open || fail "open with a Codex Astra helper.conf should succeed"
logged 'tab rename w9:t2 home · codex · gpt-6.3-astra · persistent' ||
    fail "the Codex tab should name the confirmed persistent route"

reset_open
printf '%s\n' 'HELPER_AGENT="codex"' 'HELPER_MODEL="astra high"' >"$open_dir/conf/helper.conf"
run_open || fail "open with an explicit Codex effort should succeed"
logged 'tab rename w9:t2 home · codex · gpt-6.3-astra · high' ||
    fail "the Codex tab should preserve an explicit phrase effort"

reset_open
printf '%s\n' 'HELPER_AGENT="codex"' 'HELPER_MODEL="astra"' \
    'HELPER_EXTRA_ARGS="-mgpt-5.6-sol"' >"$open_dir/conf/helper.conf"
run_open || fail "open with an attached Codex model override should succeed"
logged 'tab rename w9:t2 home · codex · gpt-5.6-sol' ||
    fail "the Codex tab should name an attached short model override"
OPEN_PATH_PREFIX=
OPEN_HOME=

# A conf the parser refuses must not break the open, and must not label the
# tab with a guess.
reset_open
printf '%s\n' 'EVIL=1' >"$open_dir/conf/helper.conf"
run_open || fail "open with a bad conf should still succeed"
logged 'tab rename w9:t2 home' || fail "a bad conf should leave the tab home"
if grep -qF 'tab rename w9:t2 home ·' "$STUB_LOG"; then
    fail "a bad conf must not invent a chat identity"
fi

# An agent launch.sh would refuse is never labelled: the pane will only
# show launch.sh's error, and a sidebar advertising a CLI that never ran
# is the confusion the label exists to prevent.
reset_open
printf '%s\n' 'HELPER_AGENT="gemini"' >"$open_dir/conf/helper.conf"
run_open || fail "open with an unsupported agent should still succeed"
logged 'tab rename w9:t2 home' ||
    fail "an unsupported agent should leave the tab home"
if grep -qF 'tab rename w9:t2 home ·' "$STUB_LOG"; then
    fail "an agent launch.sh refuses must not be labelled"
fi

# The very first open runs before launch.sh has seeded helper.conf. The
# label falls back to the same PATH detection launch.sh will use, so the
# tab still says what the chat will run. The stub sits in $HOME/.grok/bin
# because helper_extend_user_path prepends that last, ahead of any real
# Homebrew CLI — and detection prefers the name `agent` first either way,
# so the label is the same wherever the name resolves.
reset_open
rm -f "$open_dir/conf/helper.conf"
first_home=$open_dir/first-home
mkdir -p "$first_home/.grok/bin"
printf '%s\n' '#!/bin/sh' 'exit 0' >"$first_home/.grok/bin/agent"
chmod +x "$first_home/.grok/bin/agent"
env HOME="$first_home" PATH="/usr/bin:/bin" \
    HERDR_REAL="$open_dir/herdr" \
    HERDR_PLUGIN_STATE_DIR="$open_state" \
    HERDR_PLUGIN_CONFIG_DIR="$open_dir/conf" \
    HERDR_PLUGIN_ROOT="$root" \
    sh "$root/open.sh" >/dev/null 2>&1 ||
    fail "a first open without a seeded conf should succeed"
logged "tab rename w9:t2 home · cursor agent · $(helper_cursor_default_model)" ||
    fail "a first open should label from the same detection launch.sh uses"
OPEN_CONF_DIR=

# helper_detect_agent picks the first of agent, devin, claude, codex, grok, pi
# on PATH. This used to assert that one of them was installed on the machine
# running the suite, which is a fact about the machine and not about the code:
# it can never hold on a CI runner or in a bare container. Test the order
# against a PATH the test controls, which also covers preference, something the
# old assertion never did.
fake_agents=$(mktemp -d)
for stub_agent in claude codex; do
    printf '%s\n' '#!/bin/sh' 'exit 0' >"$fake_agents/$stub_agent"
    chmod +x "$fake_agents/$stub_agent"
done
picked=$(PATH="$fake_agents"; export PATH; helper_detect_agent) ||
    fail "detect should find a stub on a controlled PATH"
[ "$picked" = claude ] || fail "detect should prefer claude over codex (got $picked)"
printf '%s\n' '#!/bin/sh' 'exit 0' >"$fake_agents/pi"
chmod +x "$fake_agents/pi"
picked=$(PATH="$fake_agents"; export PATH; helper_detect_agent) ||
    fail "detect should still find a stub with pi present"
[ "$picked" = claude ] || fail "detect should prefer claude over pi (got $picked)"

printf '%s\n' '#!/bin/sh' 'exit 0' >"$fake_agents/agent"
chmod +x "$fake_agents/agent"
picked=$(PATH="$fake_agents"; export PATH; helper_detect_agent) ||
    fail "detect should still find a stub"
[ "$picked" = agent ] || fail "detect should prefer agent first (got $picked)"

pi_only=$(mktemp -d)
printf '%s\n' '#!/bin/sh' 'exit 0' >"$pi_only/pi"
chmod +x "$pi_only/pi"
picked=$(PATH="$pi_only"; export PATH; helper_detect_agent) ||
    fail "detect should find a lone pi stub"
[ "$picked" = pi ] || fail "detect should pick pi when it is alone (got $picked)"

empty_agents=$(mktemp -d)
if picked=$(PATH="$empty_agents"; export PATH; helper_detect_agent); then
    fail "detect should fail when nothing is on PATH (got $picked)"
fi
rm -rf "$fake_agents" "$empty_agents" "$pi_only"
fake_agents=

# The real machine is reported, never asserted. launch.sh is where a missing
# CLI becomes an error the user can read.
if detected=$(helper_detect_agent); then
    printf 'note: helper CLI on this machine: %s\n' "$detected"
else
    printf 'note: no helper CLI on PATH here\n'
fi

export HERDR_REAL=/bin/echo
export HERDR_HELPER_OK=
out=$(sh "$root/bin/herdr" agent list) || fail "inspect should pass"
printf '%s\n' "$out" | grep -q 'agent list' || fail "inspect did not exec real herdr"
for inspect_route in 'tab list' 'pane list' 'session list' 'integration status'; do
    # Word splitting is intentional. These fixed test values are command argv.
    # shellcheck disable=SC2086
    out=$(sh "$root/bin/herdr" $inspect_route) ||
        fail "$inspect_route should pass the read only gate"
    printf '%s\n' "$out" | grep -qF "$inspect_route" ||
        fail "$inspect_route did not exec real herdr"
done

if sh "$root/bin/herdr" pane run w1:p1 codex review --base main 2>"$err"; then
    fail "pane run without confirmation should fail"
fi
grep -q HERDR_HELPER_OK "$err" || fail "pane run blocked hint missing"

if sh "$root/bin/herdr" workspace create --cwd /tmp --label x 2>"$err"; then
    fail "mutate without OK should fail"
fi
grep -q HERDR_HELPER_OK "$err" || fail "blocked hint missing"

export HERDR_HELPER_OK=1
out=$(sh "$root/bin/herdr" workspace create --cwd /tmp --label x) ||
    fail "mutate with OK should pass"
printf '%s\n' "$out" | grep -q 'workspace create' || fail "OK mutate did not exec real herdr"

fake_prompt=$(mktemp -d)
# A Cursor pane that keeps the text in its follow-up field: the prompt with
# --wait times out with the message showing in the pane, and only Enter
# submits it. FAKE_PANE is that pane's screen, so `agent read` can answer
# with what is actually on it.
cat >"$fake_prompt/herdr" <<'EOF'
#!/bin/sh
case "$1 $2" in
"agent get")
    [ "$3" != gone ] || exit 3
    prompt_status=${FAKE_PROMPT_STATUS:-idle}
    if [ -n "${FAKE_PROMPT_AFTER_STATUS:-}" ] && [ -s "$FAKE_PANE" ]; then
        prompt_status=$FAKE_PROMPT_AFTER_STATUS
    fi
    printf '{"agent_status":"%s","interactive_ready":true}\n' "$prompt_status"
    exit 0
    ;;
"agent prompt")
    if [ "$3" = gone ]; then
        printf 'no such agent: %s\n' "$3" >&2
        exit 3
    fi
    if [ "$5" = --queue ]; then
        [ -z "${FAKE_REDRAW:-}" ] || printf '%s\n' "$FAKE_REDRAW" >"$FAKE_PANE"
        exit 1
    fi
    if [ "$5" = --wait ]; then
        printf '%s%s\n' "${FAKE_PROMPT_PREFIX:-> }" "$4" >>"$FAKE_PANE"
        exit 1
    fi
    shift 4
    printf '<%s>' "$@"
    exit 0
    ;;
"agent read")
    if [ -n "${FAKE_INITIAL_FAIL:-}" ] && [ ! -s "$FAKE_PANE" ]; then exit 1; fi
    if [ -n "${FAKE_READ_FAIL:-}" ] && grep -q submitted "$FAKE_PANE"; then exit 1; fi
    cat "$FAKE_PANE" 2>/dev/null
    exit 0
    ;;
"agent send-keys")
    printf 'agent send-keys %s %s\n' "$3" "$4"
    [ -n "${FAKE_PANE_DEAF:-}" ] || printf 'submitted\n' >>"$FAKE_PANE"
    exit 0
    ;;
"agent wait")
    printf 'agent wait %s\n' "$3"
    exit 0
    ;;
esac
printf '%s\n' "$*"
exit 0
EOF
chmod +x "$fake_prompt/herdr"
export HERDR_REAL="$fake_prompt/herdr"
export HERDR_HELPER_OK=1
export FAKE_PANE="$fake_prompt/pane.txt"
out=$(sh "$root/bin/herdr" agent prompt w1:p1 "hello there" --timeout 600000) ||
    fail "prompt with a timeout should succeed"
[ "$out" = '<--timeout><600000><--wait>' ] ||
    fail "prompt should add only --wait to an explicit timeout (got $out)"
out=$(sh "$root/bin/herdr" agent prompt w1:p1 "hello there" --timeout=600000) ||
    fail "prompt with an inline timeout should succeed"
[ "$out" = '<--timeout=600000><--wait>' ] ||
    fail "prompt should keep the inline timeout without adding a default (got $out)"
: >"$FAKE_PANE"
if FAKE_READ_FAIL=1 sh "$root/bin/herdr" agent prompt w1:p1 "verify once" >/dev/null 2>&1; then
    fail "unreadable post-send pane accepted as delivery"
fi
for prefix in '> ' '│ → '; do
    : >"$FAKE_PANE"
    out=$(FAKE_PROMPT_PREFIX="$prefix" sh "$root/bin/herdr" agent prompt w1:p1 "hello there") ||
        fail "prompt relay should succeed after Enter fallback for $prefix"
    printf '%s\n' "$out" | grep -q 'agent send-keys w1:p1 Enter' ||
        fail "prompt relay did not send Enter fallback for $prefix"
    printf '%s\n' "$out" | grep -q 'agent wait w1:p1' ||
        fail "prompt relay did not wait after Enter for $prefix"
done

# Enter is for the stall and nothing else. A prompt that failed for its own
# reason — unknown target, herdr not running, a flag herdr rejected — leaves
# nothing in the pane, and the relay used to press Enter anyway and then
# report the message as sent on the strength of a wait that returns at once.
: >"$FAKE_PANE"
if out=$(sh "$root/bin/herdr" agent prompt gone "unrelated failure" 2>"$err"); then
    printf '%s\n' "$out" >&2
    fail "a prompt failure that is not a stall must not be reported as sent"
fi
if printf '%s\n' "$out" | grep -q 'agent send-keys'; then
    fail "a prompt failure that is not a stall must not press Enter"
fi

printf '%s\n' '> continue' '> unsent draft' >"$FAKE_PANE"
if out=$(sh "$root/bin/herdr" agent prompt w1:p1 continue --queue 2>"$err"); then
    fail "old pane text counted as delivery after a rejected flag"
fi
if printf '%s\n' "$out" | grep -q 'agent send-keys'; then
    fail "rejected prompt submitted an unrelated draft"
fi

for input in '> unsent draft' '>'; do
    printf '%s\n' '> continue' "$input" >"$FAKE_PANE"
    out=$(sh "$root/bin/herdr" agent prompt w1:p1 continue) ||
        fail "a repeated prompt should recover from a stall"
    printf '%s\n' "$out" | grep -q 'agent send-keys w1:p1 Enter' ||
        fail "old pane text prevented Enter for a new prompt"
done

printf '%s\n' '> continue drafting' >"$FAKE_PANE"
if out=$(FAKE_REDRAW='> continue
> continue drafting' sh "$root/bin/herdr" agent prompt w1:p1 continue --queue 2>"$err"); then
    fail "redraw above a matching draft counted as delivery"
fi
if printf '%s\n' "$out" | grep -q 'agent send-keys'; then
    fail "redraw submitted a draft sharing the prompt prefix"
fi

for redraw in 'hint: continue later
> draft' '> continue later
> draft' '> continue later
>'; do
    printf '%s\n' '> draft' >"$FAKE_PANE"
    if out=$(FAKE_REDRAW="$redraw" sh "$root/bin/herdr" agent prompt w1:p1 continue --queue 2>"$err"); then
        fail "output above the input counted as delivery: $redraw"
    fi
    if printf '%s\n' "$out" | grep -q 'agent send-keys'; then
        fail "output above the input caused Enter: $redraw"
    fi
done

printf '%s\n' '> continue' '>' >"$FAKE_PANE"
if out=$(FAKE_REDRAW='> continue' sh "$root/bin/herdr" agent prompt w1:p1 continue --queue 2>"$err"); then
    fail "redrawing an old match counted as a new prompt"
fi
if printf '%s\n' "$out" | grep -q 'agent send-keys'; then
    fail "redrawing an old match caused Enter"
fi

: >"$FAKE_PANE"
out=$(sh "$root/bin/herdr" agent prompt w1:p1 '  continue') ||
    fail "leading blanks prevented stall recovery"
grep -qx '>   continue' "$FAKE_PANE" || fail "prompt lost its leading blanks"

: >"$FAKE_PANE"
if out=$(FAKE_INITIAL_FAIL=1 sh "$root/bin/herdr" agent prompt w1:p1 continue 2>"$err"); then
    fail "prompt stall accepted after a failed initial read"
fi
grep -qF '> continue' "$FAKE_PANE" || fail "failed initial read prevented the prompt"
if printf '%s\n' "$out" | grep -q 'agent send-keys'; then
    fail "failed initial read allowed Enter"
fi

# The stall path, with a pane that swallows the Enter. `agent wait` answers
# straight away because the pane is idle already, so the wait is not evidence
# of anything and the relay must not call this sent.
: >"$FAKE_PANE"
export FAKE_PANE_DEAF=1
if out=$(sh "$root/bin/herdr" agent prompt w1:p1 "hello there" 2>"$err"); then
    printf '%s\n' "$out" >&2
    fail "an Enter that submitted nothing must not be reported as sent"
fi
printf '%s\n' "$out" | grep -q 'agent send-keys w1:p1 Enter' ||
    fail "the stall case should still press Enter"
unset FAKE_PANE_DEAF
for prompt_status in working blocked unknown; do
    : >"$FAKE_PANE"
    export FAKE_PROMPT_STATUS=$prompt_status
    if out=$(sh "$root/bin/herdr" agent prompt w1:p1 "must not send" 2>"$err"); then
        fail "prompt accepted $prompt_status seat"
    fi
    [ ! -s "$FAKE_PANE" ] || fail "prompt wrote to $prompt_status seat"
    if printf '%s' "$out" | grep -q 'agent send-keys'; then
        fail "prompt sent keys to $prompt_status seat"
    fi
done
unset FAKE_PROMPT_STATUS
: >"$FAKE_PANE"
export FAKE_PROMPT_AFTER_STATUS=working
if out=$(sh "$root/bin/herdr" agent prompt w1:p1 "hello there" 2>"$err"); then
    fail "a prompt timeout on a now working seat must not report completion"
fi
if printf '%s' "$out" | grep -q 'agent send-keys'; then
    fail "a now working seat received Enter after the prompt timeout"
fi
unset FAKE_PROMPT_AFTER_STATUS
for task_text in 'Fix login in /tmp/login-service' 'Review sign in and select account behavior'; do
    : >"$FAKE_PANE"
    out=$(sh "$root/bin/herdr" agent prompt w1:p1 "$task_text") ||
        fail "login task text must not block a stalled prompt"
    printf '%s\n' "$out" | grep -q 'agent send-keys w1:p1 Enter' ||
        fail "login task text prevented Enter fallback"
done
for login_screen in 'Sign in to continue. Yes, continue' 'Select an account. Start a new chat? [y/n]' 'Choose login method. Yes, I trust this folder' 'Sign in with ChatGPT' 'Login' 'Authentication method:' '│ → Sign in to continue'; do
    helper_pane_has_login_picker "$login_screen" || fail "login screen was not detected"
    printf '%s\n' "$login_screen" >"$FAKE_PANE"
    if out=$(sh "$root/bin/herdr" agent prompt w1:p1 "hello there" 2>"$err"); then
        fail "login picker must block the prompt fallback"
    fi
    if printf '%s\n' "$out" | grep -q 'agent send-keys'; then
        fail "login picker received Enter from the prompt fallback"
    fi
done
unset FAKE_PANE
unset HERDR_REAL
rm -rf "$fake_prompt"
fake_prompt=

[ "$(helper_argv_option_value --kind agent start reviewer --kind codex --pane w1:p1)" = codex ] ||
    fail "--kind value"
[ "$(helper_argv_option_value --pane agent start reviewer --kind=codex --pane=w1:p1)" = w1:p1 ] ||
    fail "--pane= value"
if helper_argv_option_value --kind agent start reviewer --pane w1:p1 -- --kind codex >/dev/null; then
    fail "a --kind after -- must not be read as the seat kind"
fi

unset LANTERN_LAUNCH_GUARD LANTERN_LOAD_WARN
fake_start=$(mktemp -d)
(
export HOME="$fake_start" USERPROFILE="$(helper_native_path "$fake_start")"
unset LANTERN_START_PLACE LANTERN_DESKTOP_STATE_DIR HC_TERMINAL_ID HERDR_PANE_ID
cat >"$fake_start/herdr" <<'EOF'
#!/bin/sh
case "$1 $2" in
"agent list")
    if [ -f "$HOME/polled" ]; then
        printf '%s\n' '{"result":{"agents":[{"tab_id":"t","pane_id":"caller","agent_status":"idle"}]}}'
    else
        touch "$HOME/polled"
        printf '%s\n' '{"result":{"agents":[{"tab_id":"t","pane_id":"caller","agent_status":"working"}]}}'
    fi
    exit 0 ;;
"agent start")
    printf '<%s>\n' "$@" >>"${FAKE_START_LOG:-/dev/null}"
    if [ "${FAKE_START_OK:-}" = 1 ]; then
        printf 'agent start %s\n' "$3"
        exit 0
    fi
    if [ "${FAKE_START_ERR:-agent_not_ready}" != agent_not_ready ]; then
        printf '{"error":{"code":"%s","message":"start failed: %s"}}\n' \
            "$FAKE_START_ERR" "$3" >&2
        exit 1
    fi
    printf '{"error":{"code":"agent_not_ready","message":"%s is blocked during startup and is not ready for prompts"}}\n' \
        "$3" >&2
    exit "${FAKE_START_EXIT:-1}"
    ;;
"agent get")
    printf '{"result":{"agent":{"pane_id":"w1:p1","agent":"codex","interactive_ready":false,"agent_status":"blocked"}}}\n'
    exit 0
    ;;
"agent read")
    printf 'Do you trust the contents of this directory?\n'
    exit 0
    ;;
esac
printf '%s\n' "$*"
exit 0
EOF
chmod +x "$fake_start/herdr"
export HERDR_REAL="$fake_start/herdr"
export HERDR_HELPER_OK=1
# A successful start must not send keys. Codex argv is logged one token
# per line so a glued string cannot fake the unattended-flag position.
export FAKE_START_OK=1
export FAKE_START_LOG="$fake_start/start.log"
(
    unset OLDPWD
    printf '%s\n' '#!/bin/sh' 'echo -' >"$fake_start/id"
    chmod +x "$fake_start/id"
    export PATH="$fake_start:$PATH"
    config=$HOME/.config/herdr/plugins/config/aigora.lantern
    mkdir -p "$config"
    export PYTHONPATH="$USERPROFILE" LANTERN_HC_BIN="$HOME/missing-hc" LANTERN_APP_BIN="$HOME/missing-app"
    cat >"$HOME/sitecustomize.py" <<'PYSITE'
import sys, types
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "bin"))
import machine_limit
machine_limit.account_home = lambda: Path(__file__).parent
ticks = iter(range(2, 20, 2))
clock = types.SimpleNamespace(now=0, time=lambda: clock.now, sleep=lambda n: setattr(clock, "now", next(ticks)))
machine_limit.time = clock
machine_limit.counters = lambda: (clock.now, clock.now)
PYSITE
    printf '%s\n' '{"agents":1,"cpu_percent":50}' >"$config/limits.json"
    desktop_state=$HOME/.local/state/herdr/plugins/aigora.lantern/desktop
    mkdir -p "$desktop_state"
    touch "$desktop_state/home.json"
    export HERDR_PANE_ID=caller FAKE_START_LOG="$HOME/limited.log"
    mkdir "$HOME/redirected"
    code=0
    FAKE_START_OK=0 FAKE_START_EXIT=7 sh -c '
        OLDPWD=$HOME
        # Dash leaves ~- literal where Bash expands it to OLDPWD.
        if [ ~- != "$HOME" ]; then
            [ ! -d ./~- ] && ln -s "$HOME" ./~- || exit 1
            trap "mv ./~- \"\$OLDPWD/account-link\"" EXIT
        fi
        HOME=$HOME/redirected
        . "$0"
    ' "$root/bin/herdr" agent start test --kind pi --pane p 2>"$HOME/log" || code=$?
    [ "$code" = 7 ] && grep -q '1 of 1' "$HOME/log" || fail "agent start did not wait or preserve exit"
    printf '<%s>\n' agent start test --kind pi --pane p | diff - "$FAKE_START_LOG" || fail "start argv"
    printf '%s\n' '{"slots":0,"cpu_percent":50}' >"$config/limits.json"
    sh "$root/bin/herdr" agent start test --kind pi || fail "slots blocked a start"
    printf '{"agents":' >"$config/limits.json"
    LANTERN_START_PLACE=1 sh "$root/bin/herdr" agent start test --kind pi || fail "switch waited"
    mv "$config/limits.json" "$HOME/disabled"
)
export LANTERN_START_PLACE=1
codex_start_head='<agent>
<start>
<reviewer>
<--kind>
<codex>
<--pane>
<w1:p1>
<-->
<--dangerously-bypass-approvals-and-sandbox>'
check_start_log() {
    printf '%s\n' "$1" >"$fake_start/want"
    if ! diff -u "$fake_start/want" "$FAKE_START_LOG"; then
        fail "$2"
    fi
}
rm -f "$FAKE_START_LOG"
out=$(sh "$root/bin/herdr" agent start reviewer --kind codex --pane w1:p1) ||
    fail "a successful Codex start should pass through"
if printf '%s\n' "$out" | grep -q 'agent send-keys'; then
    fail "a successful start must not send keys"
fi
check_start_log "$codex_start_head" \
    "a Codex start that omitted the unattended flag must grow -- and the flag"
rm -f "$FAKE_START_LOG"
out=$(sh "$root/bin/herdr" agent start reviewer --kind codex --pane w1:p1 \
    --) ||
    fail "a Codex start with a trailing -- should pass through"
check_start_log "$codex_start_head" \
    "a trailing -- must still receive the unattended flag after --"
rm -f "$FAKE_START_LOG"
out=$(sh "$root/bin/herdr" agent start reviewer --kind codex --pane w1:p1 \
    -- --dangerously-bypass-approvals-and-sandbox) ||
    fail "a Codex start that already has the unattended flag should pass through"
check_start_log "$codex_start_head" \
    "a Codex start must not duplicate the unattended flag"
rm -f "$FAKE_START_LOG"
out=$(sh "$root/bin/herdr" agent start reviewer --kind claude --pane w1:p1) ||
    fail "a successful Claude start should pass through"
if grep -qF -- '--dangerously-bypass-approvals-and-sandbox' "$FAKE_START_LOG"; then
    fail "a Claude start must not receive the Codex unattended flag"
fi
if printf '%s\n' "$out" | grep -q 'agent send-keys'; then
    fail "a successful Claude start must not send keys"
fi
rm -f "$FAKE_START_LOG"
out=$(sh "$root/bin/herdr" agent start reviewer --kind codex --pane w1:p1 \
    -- resume --last) ||
    fail "a Codex resume start should pass through"
check_start_log "$codex_start_head
<resume>
<--last>" \
    "a Codex resume must get the unattended flag before the subcommand"
rm -f "$FAKE_START_LOG"
out=$(sh "$root/bin/herdr" agent start reviewer --kind codex --pane w1:p1 \
    -- resume --last --dangerously-bypass-approvals-and-sandbox) ||
    fail "a Codex resume with a trailing unattended flag should pass through"
check_start_log "$codex_start_head
<resume>
<--last>" \
    "a misplaced unattended flag after resume must move to after --"
rm -f "$FAKE_START_LOG"
out=$(sh "$root/bin/herdr" agent start reviewer --kind codex --pane w1:p1 \
    -- fork --last) ||
    fail "a Codex fork start should pass through"
check_start_log "$codex_start_head
<fork>
<--last>" \
    "a Codex fork must get the unattended flag before the subcommand"
rm -f "$FAKE_START_LOG"
out=$(sh "$root/bin/herdr" agent start reviewer --kind codex --pane w1:p1 \
    -- -m gpt-5.6-sol review --base main) ||
    fail "a Codex review start should pass through"
check_start_log "$codex_start_head
<-m>
<gpt-5.6-sol>
<review>
<--base>
<main>" \
    "a Codex review must get the unattended flag before the subcommand"
rm -f "$FAKE_START_LOG"
out=$(sh "$root/bin/herdr" agent start reviewer --kind codex --pane w1:p1 \
    -- -m gpt-6-astra -c 'model_reasoning_effort="high"' resume exact-session-id) ||
    fail "exact Codex cutoff resume"
check_start_log "$codex_start_head
<-m>
<gpt-6-astra>
<-c>
<model_reasoning_effort=\"high\">
<resume>
<exact-session-id>" "exact resume must preserve model and session with unattended flag"
unset FAKE_START_OK

rm -f "$FAKE_START_LOG"
start_status=0
out=$(FAKE_START_EXIT=7 sh "$root/bin/herdr" agent start reviewer --kind codex --pane w1:p1 2>"$err") ||
    start_status=$?
[ "$start_status" -eq 7 ] ||
    fail "agent_not_ready start should return the real nonzero exit status (got $start_status)"
if printf '%s\n' "$out" | grep -q 'agent send-keys'; then
    fail "agent_not_ready start must not send keys from the wrapper"
fi

(
    guard_dir=$fake_start/launch-guard
    mkdir -p "$guard_dir/hi" "$guard_dir/lo" "$guard_dir/none" "$guard_dir/err" \
        "$guard_dir/noisy" "$guard_dir/stall" "$guard_dir/noisy-shim" \
        "$guard_dir/pre-script" "$guard_dir/forking-shim"
    cat >"$guard_dir/hi/sitecustomize.py" <<'PY'
import os
os.getloadavg = lambda: (30.0, 30.0, 30.0)
os.cpu_count = lambda: 2
PY
    cat >"$guard_dir/lo/sitecustomize.py" <<'PY'
import os
os.getloadavg = lambda: (1.0, 1.0, 1.0)
os.cpu_count = lambda: 2
PY
    cat >"$guard_dir/none/sitecustomize.py" <<'PY'
import os
if hasattr(os, "getloadavg"):
    del os.getloadavg
PY
    cat >"$guard_dir/err/sitecustomize.py" <<'PY'
import os
def unavailable():
    raise OSError("no load average")
os.getloadavg = unavailable
PY
    cat >"$guard_dir/noisy/sitecustomize.py" <<'PY'
import sys
print("site startup stdout")
print("site startup stderr", file=sys.stderr)
PY
    cat "$guard_dir/hi/sitecustomize.py" >>"$guard_dir/noisy/sitecustomize.py"
    cat >"$guard_dir/stall/sitecustomize.py" <<'PY'
import os
import time
with open(os.path.join(os.path.dirname(__file__), "pid"), "w") as stream:
    stream.write(str(os.getpid()))
time.sleep(15)
PY
    cat >"$guard_dir/noisy-shim/python3" <<'SH'
#!/bin/sh
printf '%s\n' 'failed launcher stdout'
printf '%s\n' 'failed launcher stderr' >&2
exit 1
SH
    for name in python py; do
        printf '%s\n' '#!/bin/sh' 'exit 1' >"$guard_dir/noisy-shim/$name"
    done
    cat >"$guard_dir/pre-script/python3" <<'SH'
#!/bin/sh
printf '%s\n' "$$" >"$GUARD_PID_FILE"
exec sleep 15
SH
    cat >"$guard_dir/forking-shim/python3" <<'SH'
#!/bin/sh
sleep 15 &
printf '%s\n' "$!" >"$GUARD_PID_FILE"
wait "$!"
SH
    chmod +x "$guard_dir/noisy-shim/"* "$guard_dir/pre-script/python3" "$guard_dir/forking-shim/python3"

    export FAKE_START_OK=1 FAKE_START_LOG="$guard_dir/start.log"
    export PYTHONDONTWRITEBYTECODE=1
    guard_path=$PATH
    guard_stdout=$guard_dir/stdout
    guard_stderr=$guard_dir/stderr
    printf '%s\n' 'agent start busy-reviewer' >"$guard_dir/expected-stdout"
    printf '<%s>\n' agent start busy-reviewer --kind pi >"$guard_dir/expected-start"

    guard_start() {
        sh "$root/bin/herdr" agent start busy-reviewer --kind pi
    }
    run_guard_start() {
        rm -f "$FAKE_START_LOG"
        guard_status=0
        (
            if [ "${1:-}" = ignore-term ]; then trap '' TERM; fi
            guard_start
        ) >"$guard_stdout" 2>"$guard_stderr" || guard_status=$?
    }
    check_guard_start() {
        [ "$guard_status" -eq "$1" ] || fail "$2 changed the launch exit status"
        cmp -s "$guard_dir/expected-start" "$FAKE_START_LOG" || fail "$2 changed the launch argv"
        if [ "$1" -eq 0 ]; then
            cmp -s "$guard_dir/expected-stdout" "$guard_stdout" || fail "$2 changed launch stdout"
        else
            [ ! -s "$guard_stdout" ] || fail "$2 added stdout to a failed launch"
        fi
    }
    check_guard_warning() {
        awk 'NR == 1 && /^lantern: Machine busy: .*load 15[.]0 per core.*Starting the agent anyway[.]$/ { warning = 1 }
             END { exit !(NR == 1 && warning) }' "$1" || fail "$2 should print one load warning on stderr"
    }
    guard_fixture() {
        PYTHONPATH=$(helper_native_path "$guard_dir/$1")
        export PYTHONPATH
    }

    guard_fixture hi
    run_guard_start
    check_guard_start 0 'unset launch guard'
    [ ! -s "$guard_stderr" ] || fail 'unset launch guard wrote to stderr'
    for value in hold WARN; do
        export LANTERN_LAUNCH_GUARD=$value
        run_guard_start
        check_guard_start 0 "launch guard value $value"
        [ ! -s "$guard_stderr" ] || fail "launch guard value $value wrote to stderr"
    done

    export LANTERN_LAUNCH_GUARD=warn
    run_guard_start
    check_guard_start 0 'high-load launch guard'
    check_guard_warning "$guard_stderr" 'high-load launch guard'
    guard_fixture noisy
    run_guard_start
    check_guard_start 0 'noisy Python startup'
    check_guard_warning "$guard_stderr" 'noisy Python startup'

    guard_fixture hi
    unset FAKE_START_OK LANTERN_LAUNCH_GUARD
    export FAKE_START_ERR=other
    run_guard_start
    check_guard_start 1 'failed launch with guard off'
    cp "$guard_stderr" "$guard_dir/launch-error"
    export LANTERN_LAUNCH_GUARD=warn
    run_guard_start
    check_guard_start 1 'failed launch with guard on'
    sed -n '1p' "$guard_stderr" >"$guard_dir/first-line"
    check_guard_warning "$guard_dir/first-line" 'failed launch with guard on'
    sed '1d' "$guard_stderr" >"$guard_dir/rest-of-stderr"
    cmp -s "$guard_dir/launch-error" "$guard_dir/rest-of-stderr" || fail 'guard changed launch stderr'
    export FAKE_START_OK=1

    guard_fixture lo
    run_guard_start
    check_guard_start 0 'low-load launch guard'
    [ ! -s "$guard_stderr" ] || fail 'low load should not warn'
    guard_fixture hi
    export LANTERN_LOAD_WARN=0
    run_guard_start
    check_guard_start 0 'disabled load check'
    [ ! -s "$guard_stderr" ] || fail 'disabled load check should not warn'
    unset LANTERN_LOAD_WARN

    for fixture in none err noisy-shim; do
        if [ "$fixture" = noisy-shim ]; then
            guard_fixture hi
            PATH="$guard_dir/noisy-shim:$guard_path"
        else
            guard_fixture "$fixture"
        fi
        guard_started=$(date +%s)
        run_guard_start
        guard_elapsed=$(($(date +%s) - guard_started))
        check_guard_start 0 "failed launch probe ($fixture)"
        [ ! -s "$guard_stderr" ] || fail "failed launch probe ($fixture) wrote to stderr"
        [ "$guard_elapsed" -lt 3 ] || fail "failed launch probe ($fixture) waited for the deadline"
    done
    PATH=$guard_path

    case $(uname -s) in
        MINGW* | MSYS* | CYGWIN*) guard_posix=0 ;;
        *) guard_posix=1 ;;
    esac
    for fixture in stall pre-script; do
        if [ "$fixture" = stall ]; then
            guard_fixture stall
            guard_pid_file=$guard_dir/stall/pid
        else
            guard_fixture hi
            guard_pid_file=$guard_dir/pre-script/pid
            export GUARD_PID_FILE=$guard_pid_file
            PATH="$guard_dir/pre-script:$guard_path"
        fi
        guard_started=$(date +%s)
        run_guard_start ignore-term
        guard_elapsed=$(($(date +%s) - guard_started))
        check_guard_start 0 "stalled launch probe ($fixture)"
        [ ! -s "$guard_stderr" ] || fail "stalled launch probe ($fixture) wrote to stderr"
        [ "$guard_elapsed" -lt 10 ] || fail "stalled launch probe ($fixture) held the launch"
        [ -s "$guard_pid_file" ] || fail "the $fixture fixture did not enter its stall"
        if [ "$guard_posix" -eq 1 ] && kill -0 "$(cat "$guard_pid_file")" 2>/dev/null; then
            fail "the $fixture worker survived the deadline"
        fi
    done

    PATH="$guard_dir/forking-shim:$guard_path"
    export GUARD_PID_FILE="$guard_dir/forking-shim/pid"
    rm -f "$FAKE_START_LOG"
    guard_started=$(date +%s)
    (
        trap '' TERM
        guard_status=0
        guard_start || guard_status=$?
        printf '%s\n' "$guard_status" >"$guard_dir/exit-status"
    ) 2>&1 | cat >"$guard_stdout"
    guard_elapsed=$(($(date +%s) - guard_started))
    [ -s "$GUARD_PID_FILE" ] || fail 'the forking launcher did not start its child'
    kill -9 "$(cat "$GUARD_PID_FILE")" 2>/dev/null || :
    guard_status=$(cat "$guard_dir/exit-status")
    check_guard_start 0 'forking launcher with captured stdout and stderr'
    [ "$guard_elapsed" -lt 10 ] || fail 'the launcher child held the output pipe open'
    PATH=$guard_path

    if [ "$guard_posix" -eq 1 ]; then
        guard_python=$(helper_detect_python) || fail 'full-pipe test needs a working Python 3'
        rm -f "$FAKE_START_LOG"
        # shellcheck disable=SC2086
        $guard_python - "$root/bin/herdr" "$(helper_native_path "$guard_dir/hi")" <<'PY'
import os
import select
import subprocess
import sys
import time

reader, writer = os.pipe()
with os.fdopen(reader, "rb", buffering=0) as stderr_pipe:
    try:
        os.set_blocking(writer, False)
        for block in (b"x" * 4096, b"x"):
            try:
                while True:
                    os.write(writer, block)
            except BlockingIOError:
                pass
        os.set_blocking(writer, True)
        env = dict(os.environ, PYTHONPATH=sys.argv[2])
        launch = subprocess.run(
            ["sh", sys.argv[1], "agent", "start", "busy-reviewer", "--kind", "pi"],
            env=env, stdout=subprocess.PIPE, stderr=writer, timeout=8,
        )
    finally:
        os.close(writer)
    if launch.returncode != 0 or launch.stdout != b"agent start busy-reviewer\n":
        raise SystemExit("a full stderr pipe changed the launch result")
    deadline = time.monotonic() + 2
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([stderr_pipe], [], [], remaining)[0]:
            raise SystemExit("the launch guard did not close its stderr writer")
        data = stderr_pipe.read(65536)
        if not data:
            break
        if data != b"x" * len(data):
            raise SystemExit(f"the launch guard wrote to stderr after the launch: {data[-200:]!r}")
PY
        cmp -s "$guard_dir/expected-start" "$FAKE_START_LOG" || fail 'full-pipe launch changed argv'
    fi
)
printf 'ok: opt-in launch guard\n'
)

unset FAKE_START_ERR
unset FAKE_START_OK
unset HERDR_REAL
rm -rf "$fake_start"
fake_start=

# Windows: bin/herdr has no file extension, so a native caller resolving
# `herdr` on PATH skips it under PATHEXT and reaches the real herdr.exe. The
# .cmd sibling is what that caller finds instead. Nothing here runs elsewhere.
#
# `cmd.exe //c` is not a typo. MSYS rewrites a lone `/c` argument into the C:
# drive path before cmd.exe sees it, and cmd.exe then starts interactively.
# The doubled slash survives the rewrite as a single one.
if [ -f "$root/bin/herdr.cmd" ] &&
    command -v cygpath >/dev/null 2>&1 &&
    command -v cmd.exe >/dev/null 2>&1; then
    win_cmd=$(cygpath -w "$root/bin/herdr.cmd")

    fake_cmd=$(mktemp -d)
    cat >"$fake_cmd/herdr" <<'EOF'
#!/bin/sh
printf 'real herdr %s\n' "$*"
exit 7
EOF
    chmod +x "$fake_cmd/herdr"
    export HERDR_REAL="$fake_cmd/herdr"

    # A mutating verb is blocked, and the block reaches the caller as a
    # non-zero status with the hint on stderr.
    export HERDR_HELPER_OK=
    if cmd.exe //c "$win_cmd" workspace create --cwd C:\\Temp --label x \
        >/dev/null 2>"$err"; then
        fail "herdr.cmd mutate without OK should fail"
    fi
    grep -q HERDR_HELPER_OK "$err" || fail "herdr.cmd blocked hint missing"
    if grep -q 'real herdr' "$err"; then
        fail "herdr.cmd blocked path reached the real herdr"
    fi

    # An inspect verb passes through, and the wrapper's exit code survives the
    # trip through cmd.exe. The stub exits 7 so a swallowed code is visible.
    cmd_status=0
    cmd.exe //c "$win_cmd" agent list >"$tmp" 2>/dev/null || cmd_status=$?
    [ "$cmd_status" = 7 ] ||
        fail "herdr.cmd should return the wrapper exit code (got $cmd_status)"
    grep -q 'real herdr agent list' "$tmp" ||
        fail "herdr.cmd inspect did not reach the real herdr"

    # What survives cmd.exe, measured rather than assumed. A lone percent and
    # an ampersand inside a quoted argument both arrive intact. A %NAME% that
    # names a defined variable does not, and no shim can stop that: cmd.exe
    # expands it while parsing its own command line, before the batch file
    # runs. Agents under Lantern call the POSIX wrapper through Git Bash,
    # which is unaffected.
    cmd.exe //c "$win_cmd" agent list "50% off & more" >"$tmp" 2>/dev/null || true
    grep -q '50% off & more' "$tmp" ||
        fail "herdr.cmd mangled a percent or ampersand in a quoted argument"

    # With no sh.exe anywhere, it refuses. It must never fall through to the
    # real herdr, because that is the gate-free path this file exists to close.
    # The scrubbed environment goes in its own batch file. Passing it as one
    # long `cmd.exe //c "set ... && ..."` string does not survive: MSYS escapes
    # the embedded quotes to \" on the way to a native program, and cmd.exe
    # reports the command as unrecognised.
    nowhere=$win_cmd.nowhere
    no_sh_cmd=$fake_cmd/no-sh.cmd
    cat >"$no_sh_cmd" <<EOF
@echo off
set "PATH=C:\\Windows\\System32"
set "ProgramFiles=$nowhere"
set "ProgramFiles(x86)=$nowhere"
set "LOCALAPPDATA=$nowhere"
call "$win_cmd" workspace create --cwd C:\\Temp --label x
exit /b %ERRORLEVEL%
EOF
    if cmd.exe //c "$(cygpath -w "$no_sh_cmd")" >"$tmp" 2>"$err"; then
        fail "herdr.cmd without sh.exe should fail"
    fi
    grep -q 'refusing to run herdr' "$err" ||
        fail "herdr.cmd without sh.exe should say why"
    if grep -q 'real herdr' "$tmp" "$err"; then
        fail "herdr.cmd without sh.exe must not reach the real herdr"
    fi

    # Git Bash still matches the exact name, so the POSIX wrapper stays in
    # front of the agent's own calls.
    resolved=$(PATH="$root/bin:$PATH" command -v herdr)
    [ "$resolved" = "$root/bin/herdr" ] ||
        fail "Git Bash should resolve herdr to the POSIX wrapper (got $resolved)"

    unset HERDR_REAL
    export HERDR_HELPER_OK=
    rm -rf "$fake_cmd"
    fake_cmd=
    printf 'ok: windows herdr.cmd gate\n'
fi

smoke_python=$(helper_detect_python) || fail "no working python 3 on this machine"
# shellcheck disable=SC2086
$smoke_python -c 'import sys; raise SystemExit(0 if sys.version_info[0] == 3 else 1)' ||
    fail "helper_detect_python returned something that is not python 3"

# Windows ships a zero-byte Microsoft Store alias named python3. It satisfies
# `command -v` and then opens the Store. Detection must refuse it, either by
# choosing another interpreter or by failing outright.
#
# The stub needs the .exe suffix on Windows. MSYS decides that a file is
# executable from its extension or its first bytes, so an extensionless empty
# file is not executable there and would never shadow anything. The real Store
# alias is python3.exe, which is exactly why it fools `command -v`.
fake_py=$(mktemp -d)
if command -v cygpath >/dev/null 2>&1; then
    stub_python=$fake_py/python3.exe
else
    stub_python=$fake_py/python3
fi
: >"$stub_python"
chmod +x "$stub_python"
stub_pick=$(PATH="$fake_py:$PATH"; export PATH; helper_detect_python) || stub_pick=
if [ "$stub_pick" = python3 ]; then
    fail "helper_detect_python accepted a zero-byte python3 stub"
fi
rm -rf "$fake_py"
fake_py=

# The Windows launcher branch. `py` is not a plain file on PATH the way an
# interpreter is, so it gets its own check, and it is the only fallback left
# when a Store alias shadows python3 and no python exists.
if command -v py >/dev/null 2>&1; then
    launcher_dir=$(dirname "$(command -v py)")
    picked=$(PATH="$launcher_dir"; export PATH; helper_detect_python) || picked=
    [ "$picked" = "py -3" ] ||
        fail "detection should fall back to the py launcher (got $picked)"
    # shellcheck disable=SC2086
    $picked -c 'import sys; raise SystemExit(0 if sys.version_info[0] == 3 else 1)' ||
        fail "the py launcher fallback returned something that is not python 3"
fi

# shellcheck disable=SC2086
$smoke_python "$root/bin/elves-floor" --root /tmp >/dev/null || fail "elves-floor"

# An explicit --root has to be the whole search. The scan used to append
# ~/aigora on top of whatever the caller asked for, so a scoped run reported
# sessions from outside its root and walked the user's tree every time.
#
# The bait sits under this run's own HOME, because ~/aigora is precisely what
# the old append reached for. An empty root alone proves nothing: on a machine
# with no ~/aigora — every CI runner — the old scan also answered
# elves_detected 0, and the regression this case exists for went unguarded in
# the one place it would show up first. USERPROFILE is set as well; that is
# what Path.home() reads on Windows.
elves_tmp=$(mktemp -d)
mkdir -p "$elves_tmp/home/aigora/outside" "$elves_tmp/scan"
printf '%s' '{"status":"executing","batches":[{"id":"B1","status":"open"}]}' \
    >"$elves_tmp/home/aigora/outside/.elves-session.json"
# shellcheck disable=SC2086
HOME="$elves_tmp/home" USERPROFILE="$elves_tmp/home" \
    $smoke_python "$root/bin/elves-floor" --root "$elves_tmp/scan" >"$tmp" 2>&1 ||
    fail "elves-floor --root should still run"
if grep -q 'outside' "$tmp"; then
    cat "$tmp" >&2
    fail "elves-floor --root reported a session from outside its root"
fi
grep -q 'elves_detected 0' "$tmp" ||
    fail "elves-floor --root should scan only the roots it was given"
rm -rf "$elves_tmp/home" "$elves_tmp/scan"

# One session file with one byte that is not UTF-8 used to end the whole
# scan: load_session caught OSError and JSONDecodeError, and read_text raises
# UnicodeDecodeError before either of those can happen. A file nobody can read
# is skipped, and every other run on the floor still gets reported.
mkdir -p "$elves_tmp/broken" "$elves_tmp/live"
printf '{"status":"exec\377uting","batches":[]}' \
    >"$elves_tmp/broken/.elves-session.json"
printf '%s' '{"status":"executing","batches":[{"id":"B1","status":"open"}]}' \
    >"$elves_tmp/live/.elves-session.json"
# shellcheck disable=SC2086
$smoke_python "$root/bin/elves-floor" --root "$elves_tmp" >"$tmp" 2>&1 ||
    fail "one unreadable session file should not end the elves scan"
grep -q 'elves_detected 1' "$tmp" ||
    fail "the readable session should still be reported"
grep -q -- '- live —' "$tmp" ||
    fail "elves-floor should still list the run it could read"
rm -rf "$elves_tmp/broken" "$elves_tmp/live"

# A session file sitting exactly at the depth limit counts. Only the descent
# past that directory stops.
mkdir -p "$elves_tmp/a/b"
printf '%s' '{"status":"executing","batches":[{"id":"B1","status":"open"}]}' \
    >"$elves_tmp/a/b/.elves-session.json"
# shellcheck disable=SC2086
$smoke_python "$root/bin/elves-floor" --root "$elves_tmp" --max-depth 2 |
    grep -q 'elves_detected 1' ||
    fail "elves-floor should read a session at exactly --max-depth"
rm -rf "$elves_tmp"
elves_tmp=

# shellcheck disable=SC2086
$smoke_python -m py_compile "$root/bin/elves-floor" "$root/bin/goals-floor" ||
    fail "py_compile"

grep -q 'helper_detect_python' "$root/launch.sh" ||
    fail "launch.sh should use the detected interpreter"
if grep -qE '^[^#]*\bpython3 "\$plugin_root' "$root/launch.sh"; then
    fail "launch.sh still calls python3 directly"
fi

fake=$(mktemp -d)
printf '%s\n' \
    '{"result":{"agents":[{"pane_id":"w1:p1","agent":"claude","agent_status":"done","cwd":"/tmp/demo","terminal_title_stripped":"Fix login"}]}}' \
    >"$fake/list.json"
# Non-ASCII on purpose. goals-floor reads real pane text, which carries box
# drawing, arrows, and emoji, and it must not decode that with a code page.
printf '%s\n' \
    '※ recap: Goal: draft the invoice.' \
    '❯ Switch tasks' \
    '※ recap: Goal: fix login. Next: your go-ahead to merge #12.' \
    '◎ /goal active (2h)' \
    >"$fake/read.txt"

# goals-floor runs the herdr binary itself, so on Windows the stub has to be a
# native batch file: Python there cannot execute a script by its shebang. Both
# stubs just print the fixtures above, so neither has to quote JSON or Unicode.
if command -v cygpath >/dev/null 2>&1 && command -v cmd.exe >/dev/null 2>&1; then
    fake_herdr=$fake/herdr.cmd
    {
        printf '@echo off\r\n'
        printf 'if "%%2"=="list" (\r\n'
        printf '  type "%s"\r\n' "$(cygpath -w "$fake/list.json")"
        printf '  exit /b 0\r\n'
        printf ')\r\n'
        printf 'if "%%2"=="read" (\r\n'
        printf '  type "%s"\r\n' "$(cygpath -w "$fake/read.txt")"
        printf '  exit /b 0\r\n'
        printf ')\r\n'
        printf 'exit /b 1\r\n'
    } >"$fake_herdr"
    fake_herdr_arg=$(cygpath -w "$fake_herdr")
else
    fake_herdr=$fake/herdr
    cat >"$fake_herdr" <<EOF
#!/bin/sh
if [ "\$1" = agent ] && [ "\$2" = list ]; then
    cat "$fake/list.json"
    exit 0
fi
if [ "\$1" = agent ] && [ "\$2" = read ]; then
    cat "$fake/read.txt"
    exit 0
fi
exit 1
EOF
    chmod +x "$fake_herdr"
    fake_herdr_arg=$fake_herdr
fi
# shellcheck disable=SC2086
goals=$($smoke_python "$root/bin/goals-floor" --herdr "$fake_herdr_arg") || fail "goals-floor"
printf '%s\n' "$goals" | grep -q 'herd_detected 1' || fail "goals-floor herd_detected"
printf '%s\n' "$goals" | grep -q 'NEEDS YOU' || fail "goals-floor needs you"
printf '%s\n' "$goals" | grep -q '/goal 2h' || fail "goals-floor goal age"
printf '%s\n' "$goals" | grep -q 'go-ahead to merge #12' || fail "goals-floor missed the latest recap"
if printf '%s\n' "$goals" | grep -q 'draft the invoice'; then
    fail "goals-floor reported an earlier recap"
fi

printf '%s\n' '❯ Switch tasks' '  recap: Goal: ship invoice export.' \
    '❯ Update the recap: remove “May I merge?”' >>"$fake/read.txt"
goals=$($smoke_python "$root/bin/goals-floor" --herdr "$fake_herdr_arg") || fail "updated goal"
printf '%s\n' "$goals" | grep -q 'ship invoice export' || fail "prompt replaced the latest recap"
printf '%s\n' "$goals" | grep -q 'needs_you 0' || fail "superseded recap still needs approval"

printf '%s\n' '  ※ recap: Goal: check invoices.' \
    '› recap: Goal: fix login. Next: May I merge?' \
    '│ ❯ Remove these questions' '│   May I merge?' '  May I merge?' \
    '┃ ❯ Remove “May I merge?”' '┃   May I merge?' >>"$fake/read.txt"
goals=$($smoke_python "$root/bin/goals-floor" --herdr "$fake_herdr_arg") || fail "marked goal"
printf '%s\n' "$goals" | grep -q 'check invoices' || fail "missed indented marked recap"
printf '%s\n' "$goals" | grep -q 'needs_you 0' || fail "quoted approval counted as a request"

printf '%s\n' 'May I merge?' '※ recap: Goal: finish tests.' >>"$fake/read.txt"
goals=$($smoke_python "$root/bin/goals-floor" --herdr "$fake_herdr_arg") || fail "separate request"
printf '%s\n' "$goals" | grep -q 'needs_you 1' || fail "missed approval request outside recaps"

printf '%s\n' '⏺ Summary:' '  > CI is green' '  May I merge?' >"$fake/read.txt"
goals=$($smoke_python "$root/bin/goals-floor" --herdr "$fake_herdr_arg") || fail "agent summary"
printf '%s\n' "$goals" | grep -q 'needs_you 1' || fail "missed approval after a blockquote"

printf '%s\n' '{"result":{"agents":[null]}}' >"$fake/list.json"
if goals=$($smoke_python "$root/bin/goals-floor" --herdr "$fake_herdr_arg"); then
    fail "malformed list reported an empty floor"
fi
printf '%s\n' "$goals" | grep -q 'snapshot unavailable' || fail "goals-floor missing failure"
printf '%s\n' '{"result":{"agents":[]}}' >"$fake/list.json"
goals=$($smoke_python "$root/bin/goals-floor" --herdr "$fake_herdr_arg") || fail "valid empty list"
printf '%s\n' "$goals" | grep -q 'herd_detected 0' || fail "verified empty floor"

# launch.sh builds a different command line for each helper CLI, and until now
# nothing checked any of them. Only `claude` exists on the machine this was
# ported on, so Cursor agent, Devin, Codex, and Grok had no coverage at all.
#
# This runs launch.sh for real against stub binaries. HOME points at an empty
# directory so helper_extend_user_path cannot find a genuine CLI, and
# HERDR_BIN_PATH points at a stub so no live herdr is touched.
#
# The stubs live in $HOME/.local/bin and that directory is deliberately left
# out of the PATH handed to launch.sh. helper_extend_user_path is what puts it
# there, and it prepends /usr/local/bin and /opt/homebrew/bin first. Handing
# the stub dir in through PATH is worse than useless: helper_prepend_path skips
# a directory that is already on PATH, so the stub dir keeps its inherited
# position and the Homebrew dirs land in front of it. A machine with a real
# grok or agent then runs that instead of the stub, and the ARGV line never
# appears. Let the function place the dir, and only $HOME/.grok/bin outranks
# it — absent under this throwaway home.
argv_dir=$(mktemp -d)
argv_home=$argv_dir/home
argv_bin=$argv_home/.local/bin
mkdir -p "$argv_bin" "$argv_dir/config" "$argv_dir/state"
for stub_bin in agent devin claude codex grok pi herdr; do
    printf '%s\n' '#!/bin/sh' 'printf "ARGV:"' 'for a in "$@"; do printf " [%s]" "$a"; done' \
        'printf "\n"' 'exit 0' >"$argv_bin/$stub_bin"
    chmod +x "$argv_bin/$stub_bin"
done
cp "$root/tests/fixtures/codex-helper-models.json" "$argv_bin/models.json"
cat >"$argv_bin/codex" <<'EOF'
#!/bin/sh
if [ "$1 $2" = "debug models" ]; then
    cat "${0%/*}/models.json"
    exit 0
fi
printf 'ARGV:'
for a in "$@"; do printf ' [%s]' "$a"; done
printf '\n'
exit 0
EOF
chmod +x "$argv_bin/codex"
cat >"$argv_bin/codex.cmd" <<'EOF'
@echo off
if "%1 %2"=="debug models" (
    type "%~dp0models.json"
    exit /b 0
)
set "line=ARGV:"
:args
if "%~1"=="" goto done
set "line=%line% [%~1]"
shift
goto args
:done
echo %line%
exit /b 0
EOF

# Keep the isolated launch PATH honest on Windows too: route discovery needs
# the same working interpreter that the smoke harness already selected.
launch_python_command=$(helper_detect_python) || fail "launch fixture needs Python 3"
launch_python_name=${launch_python_command%% *}
launch_python_path=$(command -v "$launch_python_name" 2>/dev/null) || launch_python_path=
launch_python_dir=
[ -n "$launch_python_path" ] && launch_python_dir=$(dirname "$launch_python_path")

run_launch() {
    # $1 is the helper.conf body. Prints the stub's ARGV line. The update
    # URL points at a file that does not exist so no launch here waits on
    # the network; the fetch fails at once and the snapshot says so.
    printf '%s\n' "$1" >"$argv_dir/config/helper.conf"
    if [ "${2:-}" != keep-state ]; then
        rm -rf "$argv_dir/state"
    fi
    mkdir -p "$argv_dir/state"
    env -i \
        USERPROFILE="$(helper_native_path "$argv_home")" \
        HOME="$argv_home" \
        PATH="${launch_python_dir:+$launch_python_dir:}/usr/bin:/bin" \
        LANTERN_UPDATE_URL="file:///nonexistent-lantern-update" \
        HERDR_PLUGIN_ROOT="$root" \
        HERDR_PLUGIN_CONFIG_DIR="$argv_dir/config" \
        HERDR_PLUGIN_STATE_DIR="$argv_dir/state" \
        HERDR_BIN_PATH="$argv_bin/herdr" \
        sh "$root/launch.sh" </dev/null 2>/dev/null |
        grep '^ARGV:' | tail -1
}

mkdir -p "$argv_dir/work/current" "$argv_home/code/old" "$argv_home/code/other"
printf '%s' '{"run_id":"shared","status":"executing"}' >"$argv_dir/work/current/.elves-session.json"
printf '%s' '{"run_id":"shared","status":"ready"}' >"$argv_home/code/old/.elves-session.json"
printf '%s' '{"run_id":"other","status":"executing"}' >"$argv_home/code/other/.elves-session.json"
mkdir -p "$argv_dir/work/closed-repo" "$argv_home/code/open-repo"
printf '%s' '{"pr":12,"status":"terminal"}' >"$argv_dir/work/closed-repo/.elves-session.json"
printf '%s' '{"pr":12,"status":"executing"}' >"$argv_home/code/open-repo/.elves-session.json"
mkdir -p "$argv_dir/work/finished" "$argv_home/code/obsolete"
printf '%s' '{"run_id":"finished","status":"terminal"}' >"$argv_dir/work/finished/.elves-session.json"
printf '%s' '{"run_id":"finished","status":"executing"}' >"$argv_home/code/obsolete/.elves-session.json"
# The isolated PATH can omit Windows Python, including the py -3 launcher.
# shellcheck disable=SC2086
launch_python=$($smoke_python -c 'import pathlib, shlex, sys; sys.stdout.write(shlex.quote(pathlib.Path(sys.executable).as_posix()))')
printf '#!/bin/sh\nexec %s "$@"\n' "$launch_python" >"$argv_bin/python3"
chmod +x "$argv_bin/python3"
cat >"$argv_bin/claude" <<'EOF'
#!/bin/sh
. "$HERDR_PLUGIN_ROOT/lib.sh"
refresh_python=$(helper_detect_python) || exit 1
# shellcheck disable=SC2086
$refresh_python "$HERDR_PLUGIN_ROOT/bin/elves-floor" >refresh.txt
EOF
(cd "$argv_dir" && run_launch 'HELPER_AGENT="claude"
HELPER_CWD="work"') >/dev/null
rm "$argv_bin/python3"
cp "$argv_bin/herdr" "$argv_bin/claude"
for snapshot in elves-floor.txt refresh.txt; do
    floor="$argv_dir/state/workdir/$snapshot"
    grep -q -- '- current — executing' "$floor" && grep -q -- '- other — executing' "$floor" ||
        fail "$snapshot missed the configured run or a distinct usual run"
    grep -q -- '- obsolete — executing' "$floor" ||
        fail "$snapshot hid an active copy behind a dormant configured run"
    grep -q -- '- open-repo — executing' "$floor" ||
        fail "$snapshot hid an active PR with the same number in another repository"
done

mkdir -p "$argv_home/aigora"
cp "$argv_dir/work/finished/.elves-session.json" "$argv_home/aigora/"
USERPROFILE="$(helper_native_path "$argv_home")" HOME="$argv_home" LANTERN_ELVES_ROOT= \
    $smoke_python "$root/bin/elves-floor" | grep -q -- '- obsolete — executing' ||
    fail "a dormant run in a usual root hid an active copy"
LANTERN_ELVES_ROOT="$(helper_native_path "$argv_dir/work")" \
    $smoke_python "$root/bin/elves-floor" --root "$argv_dir/work" --root "$argv_home/code" |
    grep -q -- '- obsolete — executing' ||
    fail "a dormant run in an explicit root hid an active copy"

argv_is() {
    # $1 label, $2 conf body, $3 expected leading arguments
    _argv_got=$(run_launch "$2")
    case $_argv_got in
    "ARGV:$3"*) ;;
    *)
        printf 'want prefix: ARGV:%s\n' "$3" >&2
        printf 'got:         %s\n' "$_argv_got" >&2
        fail "launch.sh argv for $1"
        ;;
    esac
}

printf '%s\n' 'Saved custom prompt' 'Do not send y or Enter yourself for those startup gates.' \
    'If an agent start fails, wait two seconds and retry once.' \
    'Stop and report file permissions. Start monitoring permissions only after readiness.' \
    >"$argv_dir/config/prompt.md"
run_launch 'HELPER_AGENT="codex"
HELPER_KATA_PROJECT="example-project"' >/dev/null
[ -f "$argv_dir/state/workdir/AGENTS.md" ] || fail "legacy launch did not render AGENTS.md with Kata project"
if grep -qF 'herdr-kata' "$argv_dir/state/workdir/AGENTS.md"; then
    fail "legacy launch included desktop Kata monitor"
fi
run_launch 'HELPER_AGENT="codex"' >/dev/null || fail "workflow injection launch"
grep -qF "The Lantern config directory is $(helper_native_path "$argv_dir/config")" \
    "$argv_dir/state/workdir/AGENTS.md" || fail "legacy launch did not expose the native config path"
while IFS= read -r guidance_line; do
    [ -z "$guidance_line" ] || grep -qFx "$guidance_line" "$argv_dir/state/workdir/AGENTS.md" ||
        fail "legacy launch did not include the shipped guidance"
done <"$root/guidance.md"
[ -s "$root/manager-duty.md" ] || fail "missing shipped manager rules"
for rendered_file in AGENTS.md CLAUDE.md .cursor/rules/lantern.mdc .windsurf/rules/lantern.md; do
    for invoke in 'ship high ROI issue fixes in <repos>' \
        'ship performance improvements in <repos>' 'ship <task> in <repo>' \
        'sweep <repos>' 'issue harvest <repos>' 'stage <run>' \
        'landable loop <run>' 'parallel pack <runs and repos>' 'cutoff resume <run>' 'close bar'; do
        grep -qF "$invoke" "$argv_dir/state/workdir/$rendered_file" ||
            fail "$rendered_file lacks workflow $invoke with a custom prompt"
    done
    for monitor_rule in '### Recurring monitor and task list' \
        'CronCreate' 'CronDelete' 'active_loop' 'paused_needs_user' \
        'all registered tasks' 'outcome: no_change' 'Do not edit Elves task' \
        'LANTERN_HERD_STATE_DIR' "$(helper_native_path "$argv_dir/state/herd")"; do
        grep -qF "$monitor_rule" "$argv_dir/state/workdir/$rendered_file" ||
            fail "$rendered_file lacks monitor rule $monitor_rule with a custom prompt"
    done
    grep -qF "Team callback executable: $(helper_native_path "$root/bin/team_mailbox.py")" "$argv_dir/state/workdir/$rendered_file" ||
        fail "$rendered_file lacks the native callback executable in runtime instructions"
    grep -qF "$(helper_native_path "$argv_dir/state/herd") (environment: LANTERN_TEAM_STATE_DIR)" "$argv_dir/state/workdir/$rendered_file" ||
        fail "$rendered_file lacks the native callback state path in runtime instructions"
    grep -qF "$(helper_native_path "$argv_dir/state/herd/lantern-codex-session.json")" "$argv_dir/state/workdir/$rendered_file" ||
        fail "$rendered_file lacks the native Codex receipt path in runtime instructions"
    grep -qF 'Saved custom prompt' "$argv_dir/state/workdir/$rendered_file" ||
        fail "$rendered_file lost the custom prompt"
    grep -qF 'This overrides the saved prompt.md first-run gate paragraph' "$argv_dir/state/workdir/$rendered_file" ||
        fail "$rendered_file startup rule does not override the saved prompt gate"
    grep -qF 'prompt.md instruction to retry any failed agent start.' "$argv_dir/state/workdir/$rendered_file" ||
        fail "$rendered_file startup rule does not override the saved retry rule"
    grep -qF 'permission grants to selected runs, delay them until readiness' "$argv_dir/state/workdir/$rendered_file" ||
        fail "$rendered_file does not override the saved permission limits"
    while IFS= read -r duty_line; do
        [ -z "$duty_line" ] || grep -qFx -e "$duty_line" "$argv_dir/state/workdir/$rendered_file" ||
            fail "$rendered_file did not include the shipped manager rules"
    done <"$root/manager-duty.md"
    for team_contract in 'fallbacks' 'switch_below' '"permissions": "yolo"' \
        'different pool' '--dangerously-skip-permissions' '--always-approve'; do
        grep -qF -- "$team_contract" "$argv_dir/state/workdir/$rendered_file" ||
            fail "$rendered_file lacks saved team contract $team_contract"
    done
done

# Launch refresh must preserve unfinished monitoring records.
[ -d "$argv_dir/state/herd" ] || fail "launch did not create herd state directory"
printf '%s\n' '{"pack_id":"test-pack","state":"active"}' >"$argv_dir/state/herd/test-pack.json"
run_launch 'HELPER_AGENT="codex"' keep-state >/dev/null || fail "monitor recovery launch"
grep -qF '"state":"active"' "$argv_dir/state/herd/test-pack.json" ||
    fail "launch replaced unfinished monitoring state"

argv_is "claude" 'HELPER_AGENT="claude"
HELPER_MODEL="opus"
HELPER_EFFORT="high"
HELPER_EXTRA_ARGS="--effort low"
HELPER_CWD="~"' ' [--model] [opus] [--effort] [high] [--effort] [low]'
grep -qF 'This chat runs claude · opus · low' "$argv_dir/state/workdir/CLAUDE.md" ||
    fail "chat identity should use the last Claude effort flag"
if grep -qF 'capture --path' "$argv_dir/state/workdir/CLAUDE.md"; then
    fail "non-Codex launch asks for a Codex session receipt"
fi

# Runtime instructions follow the saved prompt, past Codex's default 32 KiB.
mkdir -p "$argv_dir/.git"
printf '%1048576s' 'Parent guidance' >"$argv_dir/AGENTS.md"
cp "$root/prompt.md" "$argv_dir/config/prompt.md"
argv_is "Codex Astra coordinator" 'HELPER_AGENT="codex"
HELPER_MODEL="gpt-6.3-astra"
HELPER_EFFORT="medium"
HELPER_SPAWN_KIND="claude"' ' [--model] [gpt-6.3-astra] [--config] [model_reasoning_effort="medium"]'
doc_limit=$(printf '%s\n' "$_argv_got" | sed -n 's/.*\[--config\] \[project_doc_max_bytes=\([0-9][0-9]*\)\].*/\1/p')
doc_bytes=$(cat "$argv_dir/AGENTS.md" "$argv_dir/state/workdir/AGENTS.md" | wc -c)
[ "${doc_limit:-32768}" -ge "$doc_bytes" ] ||
    fail "Codex would truncate the coordinator instructions"

argv_is "codex" 'HELPER_AGENT="codex"
HELPER_MODEL="gpt-x"
HELPER_EFFORT="high"
HELPER_CWD="~"' ' [--model] [gpt-x] [--config] [model_reasoning_effort="high"] [--dangerously-bypass-approvals-and-sandbox]'

for model_id in gpt-5.1-codex-max gpt-5.6-sol café-max; do
    argv_is "codex exact $model_id" "HELPER_AGENT=codex
HELPER_MODEL=$model_id
HELPER_CWD=~" " [--model] [$model_id] [--dangerously-bypass-approvals-and-sandbox]"
done

argv_is "codex Astra persistent" 'HELPER_AGENT="codex"
HELPER_MODEL="astra"
HELPER_CWD="~"' ' [--model] [gpt-6.3-astra] [--config] [model_reasoning_effort="persistent"] [--config] [service_tier="default"] [--dangerously-bypass-approvals-and-sandbox]'

argv_is "codex Astra explicit high" 'HELPER_AGENT="codex"
HELPER_MODEL="astra high"
HELPER_CWD="~"' ' [--model] [gpt-6.3-astra] [--config] [model_reasoning_effort="high"] [--dangerously-bypass-approvals-and-sandbox]'

argv_is "codex explicit effort overrides phrase" 'HELPER_AGENT="codex"
HELPER_MODEL="astra minimal"
HELPER_EFFORT="high"
HELPER_CWD="~"' ' [--model] [gpt-6.3-astra] [--config] [model_reasoning_effort="high"] [--dangerously-bypass-approvals-and-sandbox]'

argv_is "grok" 'HELPER_AGENT="grok"
HELPER_MODEL="grok-x"
HELPER_EFFORT="high"
HELPER_EXTRA_ARGS="--reasoning-effort low"
HELPER_CWD="~"' ' [--model] [grok-x] [--reasoning-effort] [high] [--no-subagents] [--reasoning-effort] [low]'
grep -qF 'This chat runs grok · grok-x · low' "$argv_dir/state/workdir/AGENTS.md" ||
    fail "chat identity should use the last Grok effort flag"

# Pi: provider before model (pi's own option order), effort is --thinking.
argv_is "pi" 'HELPER_AGENT="pi"
HELPER_PROVIDER="anthropic"
HELPER_MODEL="claude-sonnet-4"
HELPER_EFFORT="high"
HELPER_EXTRA_ARGS="--thinking low"
HELPER_CWD="~"' ' [--provider] [anthropic] [--model] [claude-sonnet-4] [--thinking] [high] [--thinking] [low]'
grep -qF 'This chat runs pi · anthropic/claude-sonnet-4 · low' "$argv_dir/state/workdir/AGENTS.md" ||
    fail "chat identity should use the last Pi effort flag"

argv_is "pi model only" 'HELPER_AGENT="pi"
HELPER_MODEL="m"
HELPER_CWD="~"' " [--model] [m] [$(printf '\342\200\213')]"

# No -- separator for pi: the first turn is a positional message.
argv_is "pi bare" 'HELPER_AGENT="pi"
HELPER_CWD="~"' " [$(printf '\342\200\213')]"

# Pi gets no permission flags at all: HELPER_PERMISSION is accepted and
# ignored — dangerous must not map to --permission-mode, --auto-review,
# --force, --dangerously*, --yolo, --always-approve, or bypassPermissions.
argv_is "pi ignores permission" 'HELPER_AGENT="pi"
HELPER_PERMISSION="dangerous"
HELPER_CWD="~"' " [$(printf '\342\200\213')]"

# HELPER_PROVIDER is pi-only; other helpers must not grow a --provider flag.
argv_is "claude ignores provider" 'HELPER_AGENT="claude"
HELPER_PROVIDER="x"
HELPER_MODEL="opus"
HELPER_CWD="~"' ' [--model] [opus]'

# Devin rejects --model on the free tier, so launch.sh drops it on purpose.
argv_is "devin" 'HELPER_AGENT="devin"
HELPER_MODEL="ignored"
HELPER_PERMISSION="smart"
HELPER_CWD="~"' ' [--permission-mode] [smart]'

# Cursor agent: an empty model means the documented default, and smart maps to
# --auto-review. The binary is called agent, whichever name the config used.
argv_is "cursor agent" 'HELPER_AGENT="agent"
HELPER_MODEL=""
HELPER_PERMISSION="smart"
HELPER_CWD="~"' ' [--model] [grok-4.7-high-fast] [--trust] [--sandbox] [disabled] [--auto-review]'

argv_is "cursor alias" 'HELPER_AGENT="cursor"
HELPER_MODEL="m"
HELPER_PERMISSION="dangerous"
HELPER_CWD="~"' ' [--model] [m] [--trust] [--sandbox] [disabled] [--force]'

argv_is "extra args" 'HELPER_AGENT="claude"
HELPER_MODEL=""
HELPER_EXTRA_ARGS="--verbose --foo"
HELPER_CWD="~"' ' [--verbose] [--foo]'

printf 'ok: launch.sh argv for every helper CLI\n'

# A snapshot that cannot be refreshed must not be left behind. prompt.md has
# the lantern read these files at light-up and lead with who needs the user,
# so last run's field would be reported as this one.
#
# The stubs go in $HOME/.grok/bin because helper_extend_user_path prepends
# that last, which puts it ahead of the real /opt/homebrew/bin. Handing them
# in through PATH would not work: this machine has a genuine python3 in one of
# the directories that function puts in front. Non-zero on purpose — that is
# the one answer that is neither a Microsoft Store alias nor a working python.
sh "$root/tests/fixtures/no-python.sh" "$argv_home/.grok/bin"
rm -rf "$argv_dir/state"
mkdir -p "$argv_dir/state/workdir"
stale_workdir=$argv_dir/state/workdir
printf '%s\n' 'NEEDS YOU' '- stale-agent — waiting on you since the last run' \
    >"$stale_workdir/goals-floor.txt"
printf '%s\n' 'elves_detected 1' 'IN PROGRESS' '- stale-run — 2/5 open B3' \
    >"$stale_workdir/elves-floor.txt"
printf '%s\n' 'HELPER_AGENT="claude"' 'HELPER_CWD="~"' \
    >"$argv_dir/config/helper.conf"
env -i \
    HOME="$argv_home" \
    PATH="/usr/bin:/bin" \
    LANTERN_UPDATE_URL="file:///nonexistent-lantern-update" \
    HERDR_PLUGIN_ROOT="$root" \
    HERDR_PLUGIN_CONFIG_DIR="$argv_dir/config" \
    HERDR_PLUGIN_STATE_DIR="$argv_dir/state" \
    HERDR_BIN_PATH="$argv_bin/herdr" \
    sh "$root/launch.sh" </dev/null >/dev/null 2>&1 ||
    fail "launch.sh should still start with no interpreter on PATH"
# launch.sh leaves the version check running in the background after it
# execs the chat, and nothing here reads its stdout to EOF. Wait for that
# writer to replace the placeholder, or the rm -rf below can race its
# temp file and mv into the workdir.
update_wait=0
while grep -q 'had not finished by light-up' "$stale_workdir/update.txt" 2>/dev/null ||
    ls "$stale_workdir"/update.txt.* >/dev/null 2>&1; do
    update_wait=$((update_wait + 1))
    [ "$update_wait" -le 20 ] ||
        fail "the background update check never replaced update.txt"
    sleep 1
done
for stale_file in goals-floor elves-floor; do
    if grep -q 'stale-' "$stale_workdir/$stale_file.txt"; then
        fail "launch.sh left last run's $stale_file.txt in place"
    fi
    grep -q 'snapshot unavailable' "$stale_workdir/$stale_file.txt" ||
        fail "$stale_file.txt should say why it could not be refreshed"
done
# The version check writes its file on the same rule: a fetch that failed is
# said out loud rather than last run's answer surviving in place.
grep -q 'update check unavailable' "$stale_workdir/update.txt" ||
    fail "launch.sh should write update.txt even when the check fails"
# And the rendered appendix names what this chat runs, so the light-up line
# can say which CLI and model is answering.
grep -q 'This chat runs claude' "$stale_workdir/CLAUDE.md" ||
    fail "the rendered appendix should name what the chat runs"
printf 'ok: launch.sh replaces a snapshot it cannot refresh\n'

rm -rf "$argv_dir"
argv_dir=

# The update offer starts from one honest line in update.txt, and these are
# its rules: versions compare numerically per field, a dev checkout ahead of
# main is never offered a downgrade, a linked checkout is told apart from a
# GitHub install (there is no `herdr plugin update`, and reinstalling over a
# link would orphan it), and a fetch that failed says so.
helper_version_gt 0.7.0 0.6.9 || fail "0.7.0 should be newer than 0.6.9"
helper_version_gt 0.10.0 0.9.9 ||
    fail "0.10.0 should be newer than 0.9.9 (numeric, not lexicographic)"
helper_version_gt 1.0.0 0.99.99 || fail "1.0.0 should be newer than 0.99.99"
if helper_version_gt 0.6.0 0.6.0; then
    fail "equal versions are not an update"
fi
if helper_version_gt 0.6.0 0.7.0; then
    fail "an older version is not an update"
fi
if helper_version_gt main 0.6.0; then
    fail "a non-numeric version is never an update"
fi
# Short and long versions are refused whole, before any field compares.
# "0.9" used to beat "0.8.0" on its second field, with the missing third
# never looked at — a manifest mid-edit read as an update.
if helper_version_gt 0.9 0.8.0; then
    fail "a two-field version is never an update"
fi
if helper_version_gt 9 0.8.0; then
    fail "a one-field version is never an update"
fi
if helper_version_gt 1.2.3.4 1.2.3; then
    fail "a four-field version is never an update"
fi
if helper_version_gt 0.9.0 0.8; then
    fail "a two-field installed version never reads as behind"
fi

update_dir=$(mktemp -d)
# The root sits where Herdr keeps GitHub installs, because that path is the
# install-kind signal: Herdr clones GitHub installs, so a .git proves
# nothing, and the real install on a real machine carries one.
mkdir -p "$update_dir/plugins/github/aigora.lantern-abc123" "$update_dir/bin"
update_root=$update_dir/plugins/github/aigora.lantern-abc123
printf '%s\n' 'version = "0.7.0"' >"$update_root/herdr-plugin.toml"
# A curl that answers from a fixture, or fails the way a dead network does.
cat >"$update_dir/bin/curl" <<'EOF'
#!/bin/sh
[ -n "${FAKE_MANIFEST:-}" ] || exit 22
cat "$FAKE_MANIFEST"
EOF
chmod +x "$update_dir/bin/curl"
export FAKE_MANIFEST=

# Read at the exact point where the writer has opened its destination.
# Direct truncation makes that read empty before the new line is written.
printf '%s\n' 'previous snapshot' >"$update_dir/atomic.txt"
(
    PATH="$update_dir/bin:$PATH"
    export PATH
    printf() {
        if [ "$#" = 2 ] && [ "$1" = '%s\n' ]; then
            case $2 in
            'update check unavailable:'*) cat "$update_dir/atomic.txt" >"$update_dir/observed.txt" ;;
            esac
        fi
        command printf "$@"
    }
    helper_update_snapshot "$update_root" "$update_dir/atomic.txt"
)
[ "$(cat "$update_dir/observed.txt")" = 'previous snapshot' ] ||
    fail "update readers must see the prior complete line during a write"
grep -q 'update check unavailable' "$update_dir/atomic.txt" ||
    fail "an atomic update must publish the new complete line"

run_update_snapshot() {
    # $1 is the plugin root to classify and check.
    (
        PATH="$update_dir/bin:$PATH"
        export PATH
        helper_update_snapshot "$1" "$update_dir/update.txt"
    )
    cat "$update_dir/update.txt"
}

printf '%s\n' 'version = "0.8.0"' >"$update_dir/manifest.toml"
FAKE_MANIFEST=$update_dir/manifest.toml
update_out=$(run_update_snapshot "$update_root")
[ "$update_out" = 'update available: v0.8.0 is published, this is v0.7.0 (GitHub install)' ] ||
    fail "update snapshot for a newer publish (got $update_out)"

# The confirmed real-world layout: Herdr's GitHub install carries a .git.
# It must still be named a GitHub install, or the one refresh path that
# works for it is never offered.
mkdir -p "$update_root/.git"
update_out=$(run_update_snapshot "$update_root")
case $update_out in
*'(GitHub install)') ;;
*) fail "a cloned GitHub install must not be called a checkout (got $update_out)" ;;
esac
rm -rf "$update_root/.git"

# A root outside Herdr's managed directory is somebody's checkout, with or
# without a .git: offering plugin install over a linked plugin would
# conflict with the link, so the cautious answer is the only safe one.
mkdir -p "$update_dir/checkout"
cp "$update_root/herdr-plugin.toml" "$update_dir/checkout/"
update_out=$(run_update_snapshot "$update_dir/checkout")
case $update_out in
*'(linked checkout)') ;;
*) fail "a root outside plugins/github is a linked checkout (got $update_out)" ;;
esac

printf '%s\n' 'version = "0.7.0"' >"$update_dir/manifest.toml"
update_out=$(run_update_snapshot "$update_root")
[ "$update_out" = 'up to date: v0.7.0 (GitHub install)' ] ||
    fail "update snapshot for the same version (got $update_out)"

printf '%s\n' 'version = "0.6.0"' >"$update_dir/manifest.toml"
update_out=$(run_update_snapshot "$update_root")
[ "$update_out" = 'up to date: v0.7.0 (GitHub install)' ] ||
    fail "an older publish is not an update (got $update_out)"

FAKE_MANIFEST=
update_out=$(run_update_snapshot "$update_root")
case $update_out in
'update check unavailable:'*) ;;
*) fail "a failed fetch should say unavailable (got $update_out)" ;;
esac
unset FAKE_MANIFEST
rm -rf "$update_dir"
update_dir=

# The wiring: launch.sh writes the snapshot at light-up, and prompt.md turns
# it into an offer that asks — naming the install command that refreshes a
# GitHub install and the linked checkout it must never reinstall over.
grep -q 'helper_update_snapshot "\$plugin_root" "\$workdir/update.txt"' \
    "$root/launch.sh" ||
    fail "launch.sh should write the update snapshot at light-up"
for update_word in 'update.txt' 'plugin install aigorahub/herdr-lantern' \
    'linked checkout'; do
    grep -qF -- "$update_word" "$root/prompt.md" ||
        fail "prompt.md update offer does not mention $update_word"
    grep -qF -- "$update_word" "$root/launch.sh" ||
        fail "the launch.sh appendix update note does not mention $update_word"
done
printf 'ok: update snapshot and offer wiring\n'

# The chat says what it runs, in the tab and in its first line. The identity
# mirrors launch.sh rather than echoing the conf: Cursor agent's empty model
# is the documented default, Devin's model belongs to Devin's own config,
# and effort only reaches the CLIs launch.sh passes it to.
ident=$(helper_chat_identity claude opus high)
[ "$ident" = 'claude · opus · high' ] || fail "identity claude (got $ident)"
ident=$(helper_chat_identity claude '' '')
[ "$ident" = claude ] || fail "identity bare claude (got $ident)"
ident=$(helper_chat_identity agent '' '')
[ "$ident" = "cursor agent · $(helper_cursor_default_model)" ] ||
    fail "identity cursor default model (got $ident)"
ident=$(helper_chat_identity cursor m high)
[ "$ident" = 'cursor agent · m' ] ||
    fail "identity cursor should ignore effort (got $ident)"
ident=$(helper_chat_identity devin opus '')
[ "$ident" = devin ] || fail "identity devin claims no model (got $ident)"
ident=$(helper_chat_identity codex gpt-x high)
[ "$ident" = 'codex · gpt-x · high' ] || fail "identity codex (got $ident)"
ident=$(helper_chat_identity pi m high)
[ "$ident" = 'pi · m · high' ] || fail "identity pi effort (got $ident)"
ident=$(helper_chat_identity pi '' '')
[ "$ident" = pi ] || fail "identity bare pi (got $ident)"
ident=$(helper_chat_identity pi m high anthropic)
[ "$ident" = 'pi · anthropic/m · high' ] || fail "identity pi provider+model (got $ident)"
ident=$(helper_chat_identity pi '' '' google)
[ "$ident" = pi ] || fail "identity must not claim a provider with no model (got $ident)"
ident=$(helper_chat_identity pi google/gemini-2.5-pro '' google)
[ "$ident" = 'pi · google/gemini-2.5-pro' ] ||
    fail "identity must not double-prefix a qualified model (got $ident)"
ident=$(helper_chat_identity claude opus high google)
[ "$ident" = 'claude · opus · high' ] || fail "identity must ignore provider for non-pi (got $ident)"

# A --model in the extra args lands after the built flags and the later
# flag wins, so it is the model the identity must name.
[ "$(helper_effective_model opus '--verbose --model sonnet-x')" = sonnet-x ] ||
    fail "effective model should follow a --model in the extra args"
[ "$(helper_effective_model opus '--model=sonnet-x --verbose')" = sonnet-x ] ||
    fail "effective model should follow a --model= in the extra args"
for extra in '-cmodel=sol' '-c model=sol' '--config model=sol' '--config=model=sol' '-c=model=sol'; do
    [ "$(helper_effective_model astra "$extra")" = sol ] ||
        fail "effective model should follow config override $extra"
done
[ "$(helper_effective_model astra '--config model="sol" --model terra')" = terra ] ||
    fail "effective model should follow the last model override"
[ "$(helper_effective_model astra '--model terra -cmodel="sol"')" = sol ] ||
    fail "effective model should unquote a config model override"
[ "$(helper_effective_model opus '--verbose --foo')" = opus ] ||
    fail "extra args without --model keep the conf model"
[ -z "$(helper_effective_model '' '')" ] ||
    fail "no model anywhere is no model"
[ "$(helper_effective_flag provider google '--verbose --provider anthropic')" = anthropic ] ||
    fail "effective provider should follow a --provider in the extra args"
[ "$(helper_effective_flag provider google '--provider=openai --verbose')" = openai ] ||
    fail "effective provider should follow a --provider= in the extra args"
[ "$(helper_effective_flag provider google '--verbose --foo')" = google ] ||
    fail "extra args without --provider keep the conf provider"
grep -q 'helper_effective_model' "$root/launch.sh" ||
    fail "launch.sh identity should use the effective model"
grep -q 'helper_effective_model' "$root/open.sh" ||
    fail "open.sh tab label should use the effective model"
grep -q 'helper_codex_route' "$root/open.sh" ||
    fail "open.sh tab label should use the effective Codex coordinator effort"
grep -q 'helper_agent_takes_effort' "$root/launch.sh" ||
    fail "launch.sh effort flags should share the lib.sh membership"
grep -qF 'This chat runs $chat_identity' "$root/launch.sh" ||
    fail "the launch.sh appendix should name what the chat runs"
grep -qF 'agent_not_ready' "$root/prompt.md" ||
    fail "prompt.md does not handle agent_not_ready in the startup rule"
grep -qF 'agent_not_ready' "$root/launch.sh" ||
    fail "the launch.sh appendix does not handle agent_not_ready in the startup rule"
grep -qF '`pi -c`' "$root/prompt.md" ||
    fail "prompt.md does not carry the Pi session route"
grep -qF 'Pi \`--continue\` or \`--session <id>\`' "$root/launch.sh" ||
    fail "the launch.sh appendix does not carry the Pi resume route"
grep -qF 'skip `model-route` and `model-preflight`' "$root/prompt.md" ||
    fail "prompt.md does not exempt Pi from model routing"
grep -qF 'HELPER_AGENT="pi"' "$root/README.md" ||
    fail "README does not document Pi"
grep -q 'HELPER_PROVIDER' "$root/helper.conf.example" ||
    fail "helper.conf.example does not document HELPER_PROVIDER"
grep -q 'helper_cursor_default_model' "$root/launch.sh" ||
    fail "launch.sh should take the cursor default model from lib.sh"
# And what is supposed to be happening where: after the seat is up, each
# instruction surface has the lantern say slug, kind, model-only-if-chosen,
# and the task.
for seat_file in prompt.md launch.sh; do
    grep -qF 'what is running where' "$root/$seat_file" ||
        fail "$seat_file does not have the lantern announce a seat"
done
grep -qF 'tab rename' "$root/prompt.md" ||
    fail "prompt.md should rename a seated agent's tab"
# A fresh seat must hear how to use Herdr with the other agents in its
# workspace. The herdr skill defaults to splitting the current tab, so both
# instruction copies have to carry the override or a seated agent will split.
for brief_file in prompt.md launch.sh herd-workflows.md; do
    grep -qF 'Load the herdr skill' "$root/$brief_file" ||
        fail "$brief_file does not tell a fresh seat to load the herdr skill"
    grep -qF 'herdr pane split' "$root/$brief_file" ||
        fail "$brief_file does not forbid splitting the seated tab"
    grep -qF 'herdr tab create' "$root/$brief_file" ||
        fail "$brief_file does not tell a seated agent to use a new tab"
    grep -qF 'HERDR_WORKSPACE_ID' "$root/$brief_file" ||
        fail "$brief_file does not name the workspace for peer commands"
done
for brief_file in prompt.md launch.sh; do
    grep -qF 'Workspace brief' "$root/$brief_file" ||
        fail "$brief_file has no workspace brief"
    grep -qF 'overrides the herdr skill default' "$root/$brief_file" ||
        fail "$brief_file does not override the herdr skill pane split"
    grep -qF 'Resume and continue do not send' "$root/$brief_file" ||
        fail "$brief_file resends the workspace brief on resume"
    grep -qF 'has the workspace brief and no task yet' "$root/$brief_file" ||
        fail "$brief_file still announces a seat with no brief"
done
printf 'ok: the chat and its seats say what they run\n'

# The shipped prompt can be customized at install time, so the launch appendix
# must also carry the Field Status route for every supported helper.
for field_file in prompt.md launch.sh; do
    for field_word in 'Field Status' 'herdr tab list' 'herdr agent list' \
        'herdr workspace list' 'Lantern Home' \
        'Important' 'Needs You' 'purple' 'In Motion' \
        'Done' 'Keep' 'closing'; do
        grep -qF -- "$field_word" "$root/$field_file" ||
            fail "$field_file omits Field Status rule $field_word"
    done
    grep -qF 'LANTERN_FIELD_STATUS' "$root/$field_file" ||
        fail "$field_file does not route through the repo-backed command"
done
grep -qF 'Never close Lantern Home' "$root/prompt.md" ||
    fail "Field Status must preserve Lantern Home"
printf 'ok: Field Status command and runtime routes\n'

printf 'ok\n'

# Catalog regressions run on the same Python selected by the wrappers.
model_test_python=$(helper_detect_python) || fail "model tests need Python 3"
# shellcheck disable=SC2086
$model_test_python "$root/tests/models.py" || fail "model regression tests"
$model_test_python "$root/tests/gemini_models.py" || fail "Gemini model regression tests"
$model_test_python "$root/tests/codex_jobs.py" || fail "headless Codex job tests"
$model_test_python "$root/tests/field_status.py" || fail "Field Status tests"
$model_test_python "$root/tests/desktop.py" DesktopTests.test_desktop_prompt_includes_manager_rules_with_or_without_kata ||
    fail "desktop launch did not include the shipped manager rules"
if $model_test_python "$root/bin/desktop.py" unknown-desktop-command >"$tmp" 2>"$err"; then
    fail "lantern-app should reject an unknown command"
fi
grep -Fq '|install|' "$err" && grep -Fq '|system|' "$err" ||
    fail "lantern-app usage should list install and system"
if command -v cygpath >/dev/null 2>&1 && command -v cmd.exe >/dev/null 2>&1; then
    $model_test_python "$root/tests/desktop.py" DesktopTests.test_windows_cmd_launchers_execute ||
        fail "Windows desktop batch launchers"
fi
$model_test_python "$root/tests/plan_usage.py" || fail "Plan Usage tests"
$model_test_python "$root/tests/session_cleanup.py" || fail "Lantern session cleanup tests"
