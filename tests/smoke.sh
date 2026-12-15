#!/bin/sh
# Fast checks: syntax, config parse, desktop onboarding, and Python test suites.
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
cd "$root"

fail() {
    printf 'FAIL: %s\n' "$1" >&2
    exit 1
}

for f in lib.sh bin/lantern-app bin/lantern-app-read bin/onboard bin/model-route bin/model-preflight bin/codex-headless bin/team-mailbox bin/field-status bin/plan-usage tests/smoke.sh; do
    sh -n "$f" || fail "sh -n $f"
done

# shellcheck disable=SC1091
. "$root/lib.sh"

tmp=$(mktemp)
err=$(mktemp)
onboard_cli=
trap 'rm -f "$tmp" "$err"; [ -n "$onboard_cli" ] && rm -rf "$onboard_cli"' EXIT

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

printf '%s\r\n' '# Windows config' '' 'HELPER_AGENT="pi"' 'HELPER_SPAWN_KIND="claude"' >"$tmp"
helper_parse_conf "$tmp" || fail "parse CRLF config"
helper_conf_set_keys "$tmp" HELPER_SPAWN_KIND codex || fail "update CRLF config"
[ "$HELPER_AGENT" = pi ] && [ "$HELPER_SPAWN_KIND" = codex ] || fail "preserve CRLF settings"
printf 'HELPER_MODEL="bad\rvalue"\r\n' >"$tmp"
if helper_parse_conf "$tmp" 2>/dev/null; then
    fail "accepted an embedded carriage return"
fi

printf '%s\n' 'HELPER_AGENT="devin; rm -rf /"' >"$tmp"
if helper_parse_conf "$tmp" 2>/dev/null; then
    fail "accepted unsafe value"
fi

printf '%s\n' 'EVIL=1' >"$tmp"
if helper_parse_conf "$tmp" 2>/dev/null; then
    fail "accepted unknown key"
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

HELPER_SPAWN_KIND=cursor
HELPER_SPAWN_MODEL="cursor grok 4.6 high fast"
HELPER_SPAWN_EFFORT=""
[ "$(helper_spawn_summary)" = "cursor · cursor grok 4.6 high fast" ] ||
    fail "spawn summary with a model"
HELPER_SPAWN_MODEL=""
[ "$(helper_spawn_summary)" = "cursor · live default" ] ||
    fail "spawn summary without a model"

onboard_cli=$(mktemp -d)
onboard_state=$onboard_cli/marker-state
[ "$(helper_onboard_needed "$onboard_state")" = 1 ] ||
    fail "a new install should need first-run setup"
[ ! -f "$onboard_state/onboarded" ] ||
    fail "first-run setup should not mark onboarded yet"
helper_onboard_mark "$onboard_state" || fail "onboard mark"
[ "$(helper_onboard_needed "$onboard_state")" = 0 ] ||
    fail "a marked install should not interview again"

onboard_out=$onboard_cli/out.txt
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

# Desktop onboarding verifies hc and herdr-app without requiring legacy herdr.
(
    export LANTERN_CONFIG_DIR="$onboard_cli/desktop config"
    export LANTERN_DESKTOP_STATE_DIR="$onboard_cli/desktop state"
    mkdir -p "$onboard_cli/bin"
    for tool in hc herdr-app codex; do
        printf '%s\n' '#!/bin/sh' 'exit 0' > "$onboard_cli/bin/$tool"
        chmod +x "$onboard_cli/bin/$tool"
    done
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
)

printf 'ok: shell syntax, config, and desktop onboarding\n'

# Catalog and runtime test suites run on the same Python selected by the wrappers.
model_test_python=$(helper_detect_python) || fail "model tests need Python 3"
# shellcheck disable=SC2086
$model_test_python "$root/tests/models.py" || fail "model regression tests"
$model_test_python "$root/tests/gemini_models.py" || fail "Gemini model regression tests"
$model_test_python "$root/tests/codex_jobs.py" || fail "headless Codex job tests"
$model_test_python "$root/tests/field_status.py" || fail "Field Status tests"
$model_test_python "$root/tests/teams.py" || fail "Team transport tests"
for suite in agent_switch handoff floors tab_copy; do
    $model_test_python "$root/tests/$suite.py" || fail "Desktop $suite tests"
done
$model_test_python "$root/tests/desktop.py" DesktopTests.test_desktop_prompt_includes_manager_rules_with_or_without_kata ||
    fail "desktop launch did not include the shipped manager rules"
if $model_test_python "$root/bin/desktop.py" unknown-desktop-command >"$tmp" 2>"$err"; then
    fail "lantern-app should reject an unknown command"
fi
grep -Fq '|install|' "$err" && grep -Fq '|system|' "$err" && grep -Fq '|tab-copy|' "$err" ||
    fail "lantern-app usage should list install, system, and tab-copy"
if command -v cygpath >/dev/null 2>&1 && command -v cmd.exe >/dev/null 2>&1; then
    $model_test_python "$root/tests/desktop.py" DesktopTests.test_windows_cmd_launchers_execute ||
        fail "Windows desktop batch launchers"
fi
$model_test_python "$root/tests/plan_usage.py" || fail "Plan Usage tests"
