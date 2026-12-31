"""Model routing tests. Catalog fixtures never launch a model session."""

import importlib.util
import io
import json
import os
import subprocess
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, BIN / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


route = load("model_route", "model-route.py")
preflight = load("model_preflight", "model-preflight.py")


def codex_catalog(fast=False, persistent=False):
    efforts = ("low", "medium", "high", "xhigh", "max", "ultra")
    if persistent:
        efforts += ("persistent",)
    return json.dumps({"models": [
        {"slug": "gpt-6-astra", "display_name": "GPT-6-Astra", "visibility": "list",
         "default_reasoning_level": "medium",
         "supported_reasoning_levels": [{"effort": level} for level in efforts],
         "service_tiers": [{"id": "live-fast", "name": "Fast"}] if fast else [],
         "additional_speed_tiers": ["fast"] if fast else []},
        {"slug": "gpt-5.5", "display_name": "GPT-5.5", "visibility": "list",
         "default_reasoning_level": "medium",
         "supported_reasoning_levels": [{"effort": "medium"}]},
    ]})


CLAUDE_HELP = """
  --effort <level>  Effort level (low, medium, high, xhigh, max)
  --model <model>   Use 'fable', 'opus', or 'sonnet', or 'claude-fable-5-1'.
  -n, --name <name> A name such as 'not-a-model'
"""
CLAUDE_CATALOG = (Path(__file__).parent / "fixtures/claude-models.json").read_text()


def claude_catalog_with_badged_opus():
    # Matches the live initialization catalog: Opus's value/resolvedModel now
    # carry a terminal-style "[1m]" context badge and there is no bare
    # "opus"/"claude-opus-5" row at all.
    catalog = json.loads(CLAUDE_CATALOG)
    for row in catalog["response"]["response"]["models"]:
        if row["displayName"] == "Opus":
            row["value"] = "opus[1m]"
            row["resolvedModel"] = "claude-opus-5[1m]"
            row["displayName"] = "Opus (1M context)"
    return json.dumps(catalog)


def claude_read(command, *, input_text=None, **_):
    if command == ["claude", "--help"]:
        return CLAUDE_HELP.replace("claude-fable-5-1", "claude-fable-5")
    return CLAUDE_CATALOG


CURSOR = """Available models
claude-fable-5-high - Claude Fable 5 1M
claude-fable-5-1-high - Claude Fable 5.1 1M
claude-fable-5-1-thinking-high - Claude Fable 5.1 1M Thinking
claude-fable-5-1-max - Claude Fable 5.1 1M Max
"""


class Models(unittest.TestCase):
    def test_astra_spoken_phrases_and_default(self):
        with patch.object(route, "run_catalog", return_value=codex_catalog()) as read:
            for phrase in ("astra", "gpt-6 astra", "gpt-6-astra", "default"):
                result = route.codex_route(phrase)
                self.assertEqual(result["model"], "gpt-6-astra")
                self.assertEqual(result["effort"], "medium")
                self.assertFalse(result["fast"])
                self.assertEqual(result["service_tier"], "default")
                self.assertEqual(result["argv"], ["-m", "gpt-6-astra", "-c", 'model_reasoning_effort="medium"', "-c", 'service_tier="default"'])
            read.assert_called_with(["codex", "debug", "models"])

    def test_astra_all_efforts(self):
        with patch.object(route, "run_catalog", return_value=codex_catalog()):
            for effort in ("low", "medium", "high", "xhigh", "max", "ultra"):
                self.assertEqual(route.codex_route(f"astra {effort}")["effort"], effort)
            for phrase in ("astra minimal", "astra none", "astra low high"):
                with self.assertRaises(route.RouteError):
                    route.codex_route(phrase)

    def test_astra_persistent_and_coordinator_default_are_catalog_gated(self):
        catalog = json.loads(codex_catalog(persistent=True))
        catalog["models"][1]["supported_reasoning_levels"] = [
            {"effort": "medium"}, {"effort": "persistent"}
        ]
        with patch.object(route, "run_catalog", return_value=json.dumps(catalog)):
            self.assertEqual(route.codex_route("astra persistent")["effort"], "persistent")
            self.assertEqual(route.codex_route("default", coordinator=True)["effort"], "persistent")
            self.assertEqual(route.codex_route("default", coordinator=True)["coordinator_effort"], "persistent")
            self.assertEqual(route.codex_route("astra high", coordinator=True)["effort"], "high")
            self.assertEqual(route.codex_route("astra high", coordinator=True)["coordinator_effort"], "high")
            self.assertEqual(route.codex_route("gpt-5.5", coordinator=True)["effort"], "medium")
            self.assertEqual(route.codex_route("gpt-5.5", coordinator=True)["coordinator_effort"], "")

        with patch.object(route, "run_catalog", return_value=codex_catalog()):
            self.assertEqual(route.codex_route("default", coordinator=True)["effort"], "medium")

    def test_codex_explicit_overrides_can_ignore_superseded_phrase_settings(self):
        with patch.object(route, "run_catalog", return_value=codex_catalog()):
            result = route.codex_route("astra persistent", ignore_effort=True)
            self.assertEqual(result["model"], "gpt-6-astra")
            self.assertEqual(result["effort"], "medium")
            self.assertFalse(result["fast"])
            result = route.codex_route("astra fast", ignore_fast=True)
            self.assertEqual(result["model"], "gpt-6-astra")
            self.assertEqual(result["service_tier"], "default")
            self.assertFalse(result["fast"])

    def test_non_astra_persistent_default_is_not_a_coordinator_override(self):
        catalog = json.loads(codex_catalog())
        catalog["models"][1]["default_reasoning_level"] = "persistent"
        catalog["models"][1]["supported_reasoning_levels"].append({"effort": "persistent"})
        with patch.object(route, "run_catalog", return_value=json.dumps(catalog)):
            result = route.codex_route("gpt-5.5", coordinator=True)
        self.assertEqual(result["effort"], "persistent")
        self.assertEqual(result["coordinator_effort"], "")

    def test_astra_without_default_or_persistent_keeps_empty_effort(self):
        catalog = json.loads(codex_catalog())
        catalog["models"][0].pop("default_reasoning_level")
        with patch.object(route, "run_catalog", return_value=json.dumps(catalog)):
            result = route.codex_route("astra", coordinator=True)
        self.assertEqual(result["model"], "gpt-6-astra")
        self.assertIsNone(result["effort"])
        self.assertEqual(result["coordinator_effort"], "")

    def test_gpt6_sol_and_luna_need_a_generation(self):
        catalog = json.dumps({"models": [
            {"slug": "gpt-6-sol", "display_name": "GPT-6-Sol", "visibility": "list",
             "default_reasoning_level": "medium",
             "supported_reasoning_levels": [{"effort": "high"}, {"effort": "medium"}]},
            {"slug": "gpt-6-luna", "display_name": "GPT-6-Luna", "visibility": "list",
             "default_reasoning_level": "medium",
             "supported_reasoning_levels": [{"effort": "medium"}, {"effort": "high"}, {"effort": "max"}]},
            {"slug": "gpt-5.6-sol", "display_name": "GPT-5.6-Sol", "visibility": "list",
             "default_reasoning_level": "low",
             "supported_reasoning_levels": [{"effort": "high"}, {"effort": "low"}]},
            {"slug": "gpt-5.6-luna", "display_name": "GPT-5.6-Luna", "visibility": "list",
             "default_reasoning_level": "medium",
             "supported_reasoning_levels": [{"effort": "high"}]},
        ]})
        with patch.object(route, "run_catalog", return_value=catalog):
            self.assertEqual(route.codex_route("gpt-6 sol high")["model"], "gpt-6-sol")
            self.assertEqual(route.codex_route("6 sol")["effort"], "medium")
            self.assertEqual(route.codex_route("gpt-6 luna")["model"], "gpt-6-luna")
            with self.assertRaisesRegex(route.RouteError, "ultra"):
                route.codex_route("gpt-6 luna ultra")
            for phrase in ("sol", "sol high", "luna"):
                with self.assertRaisesRegex(route.RouteError, "ambiguous"):
                    route.codex_route(phrase)

    def test_cursor_agent_only_catalog(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, PATH=tmp):
            binary = Path(tmp) / ("cursor-agent.cmd" if os.name == "nt" else "cursor-agent")
            row = "gpt-5.6-sol-high-fast - GPT Sol"
            if os.name == "nt":
                binary.write_text(f'@echo off\nif "%1"=="--list-models" echo {row}\n')
            else:
                binary.write_text(f'#!/bin/sh\n[ "$1" = --list-models ] && echo "{row}"\n')
                binary.chmod(0o755)
            self.assertEqual(route.cursor_route("default")["model"], "gpt-5.6-sol-high-fast")
            self.assertEqual(self.check("cursor", "gpt-5.6-sol-high-fast", "high")[0], 0)

    def test_cursor_current_openai_and_grok_ids(self):
        catalog = """Available models
grok-4.7-high-fast - Grok 4.7 High Fast
cursor-grok-4.6-high-fast - Cursor Grok 4.6 Fast
gpt-5.3-codex-high-fast - Codex 5.3 High Fast
claude-opus-5-5-high-fast - Claude Opus 5.5 1M High Fast
"""
        with patch.object(route, "run_catalog", return_value=catalog):
            self.assertEqual(route.cursor_route("grok 4.7 high fast")["model"], "grok-4.7-high-fast")
            self.assertEqual(route.cursor_route("codex 5.3 high fast")["model"], "gpt-5.3-codex-high-fast")
            self.assertEqual(route.cursor_route("opus 5.5 high fast")["model"], "claude-opus-5-5-high-fast")
            with self.assertRaises(route.RouteError):
                route.cursor_route("cursor grok 4.7 high fast")

    def test_fast_ids_and_cursor_metadata(self):
        with patch.object(route, "run_catalog", return_value="gpt-5.6-sol-high-fast - Sol High Fast"):
            resolved = route.cursor_route("5.6 sol")
            self.assertEqual((resolved["effort"], resolved["fast"]), ("high", True))
        with patch.object(route, "run_catalog", return_value="  - grok-4.7\n  - grok-4.7-fast"):
            self.assertEqual(route.grok_route("grok-4.7-fast")["model"], "grok-4.7-fast")

        with patch.object(route, "run_catalog", return_value="  - grok-4.7-fast\n  - grok-4.7-high-fast"):
            self.assertEqual(route.grok_route("use grok-4.7-high-fast")["model"], "grok-4.7-high-fast")

    def test_fugu_missing_regular_tier_and_empty_efforts(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {"CODEX_HOME": home}):
            path = Path(home) / "fugu.json"
            models = [{"slug": name, "visibility": "list", "supported_reasoning_levels": [{"effort": "xhigh"}]}
                      for name in ("fugu-max", "fugu-ultra-v2.0", "fugu-ultra-v1.0")]
            path.write_text(json.dumps({"models": models}))
            with self.assertRaises(route.RouteError):
                route.fugu_route("fugu deep")
            self.assertNotIn("fugu-ultra-v1.0", preflight.fugu_models())
            path.write_text(json.dumps({"models": [{"slug": "fugu", "visibility": "list"}]}))
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(preflight.check("fugu", "missing", "high"), 3)
            self.assertFalse(json.loads(output.getvalue()).get("substitute"))

            path.write_text(json.dumps({"models": [{"slug": "fugu", "visibility": "list",
                                                   "supported_reasoning_levels": [{"effort": ""}]}]}))
            with self.assertRaises(route.RouteError):
                route.fugu_route("default")

    def test_grok_default_prefers_47_over_build_fast(self):
        catalog = """Available models:
  - grok-4.7
  * grok-4.7-build-fast (default)
  - grok-4.6
"""
        with patch.object(route, "run_catalog", return_value=catalog):
            result = route.grok_route("default")
            self.assertEqual(result["argv"], ["-m", "grok-4.7-build-fast", "--reasoning-effort", "medium"])
            self.assertEqual(route.grok_route("grok 4.7 build fast")["model"], "grok-4.7-build-fast")

    def test_badged_opus_pins_resolved_model(self):
        catalog = json.dumps({"type": "control_response", "response": {
            "subtype": "success", "request_id": "lantern-model-catalog", "response": {"models": [
                {"value": "opus[1m]", "resolvedModel": "claude-opus-5-5[1m]",
                 "displayName": "Opus (1M context)",
                 "supportedEffortLevels": ["low", "medium", "high", "xhigh", "max"]},
                {"value": "claude-fable-5-1[1m]", "resolvedModel": "claude-fable-5-1",
                 "displayName": "Fable",
                 "supportedEffortLevels": ["low", "medium", "high", "xhigh", "max"]},
            ]}}})

        def read(command, *, input_text=None, **_):
            if command == ["claude", "--help"]:
                return CLAUDE_HELP
            return catalog

        with patch.object(route, "run_catalog", side_effect=read):
            result = route.claude_route("opus high")
            self.assertEqual(result["argv"], ["--model", "claude-opus-5-5[1m]", "--effort", "high"])
            self.assertEqual(route.claude_route("fable high")["model"], "claude-fable-5-1")

    def test_fugu_routes_current_catalog(self):
        catalog = json.dumps({"models": [
            {"slug": "fugu-max", "display_name": "Fugu Max", "visibility": "list",
             "supported_reasoning_levels": [{"effort": "high"}, {"effort": "xhigh"}]},
            {"slug": "fugu-ultra-v2.0", "display_name": "Fugu Ultra v2.0", "visibility": "list",
             "supported_reasoning_levels": [{"effort": "high"}, {"effort": "xhigh"}]},
            {"slug": "fugu-ultra", "display_name": "Fugu Ultra", "visibility": "list",
             "supported_reasoning_levels": [{"effort": "high"}, {"effort": "xhigh"}]},
            {"slug": "fugu", "display_name": "Fugu", "visibility": "list",
             "supported_reasoning_levels": [{"effort": "high"}, {"effort": "xhigh"}]},
            {"slug": "fugu-ultra-v1.1", "display_name": "Fugu Ultra v1.1", "visibility": "list",
             "supported_reasoning_levels": [{"effort": "high"}, {"effort": "xhigh"}, {"effort": "max"}]},
            {"slug": "fugu-ultra-v1.0", "display_name": "Fugu Ultra v1.0", "visibility": "list",
             "supported_reasoning_levels": [{"effort": "high"}, {"effort": "xhigh"}]},
        ]})
        with tempfile.TemporaryDirectory() as home:
            path = os.path.join(home, "fugu.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(catalog)
            with patch.dict(os.environ, {"CODEX_HOME": home}):
                default = route.fugu_route("default")
                self.assertEqual(default["model"], "fugu")
                self.assertEqual(default["effort"], "high")
                self.assertEqual(route.fugu_route("fugu")["model"], "fugu")
                self.assertEqual(route.fugu_route("fugu deep")["model"], "fugu")
                self.assertEqual(route.fugu_route("fugu deep")["effort"], "xhigh")
                self.assertEqual(route.fugu_route("fugu ultra deep")["effort"], "xhigh")
                with self.assertRaises(route.RouteError):
                    route.fugu_route("fugu deep high")
                self.assertEqual(route.fugu_route("fugu ultra")["model"], "fugu-ultra-v2.0")
                self.assertEqual(route.fugu_route("fugu max")["model"], "fugu-max")
                self.assertEqual(route.fugu_route("ultra max")["model"], "fugu-ultra-v1.1")
                self.assertEqual(route.fugu_route("fugu ultra max")["model"], "fugu-ultra-v1.1")
                self.assertEqual(route.fugu_route("fugu-ultra-v1.1 max")["effort"], "max")
                with self.assertRaises(route.RouteError):
                    route.fugu_route("fugu-ultra-v1.0")

    def test_bare_generation_requires_choice(self):
        with patch.object(route, "run_catalog", return_value=codex_catalog()):
            for phrase in ("gpt-6", "gpt 6 high", "codex gpt-6"):
                with self.assertRaisesRegex(route.RouteError, "ambiguous"):
                    route.codex_route(phrase)
            self.assertEqual(route.codex_route("gpt-5.5")["model"], "gpt-5.5")
            with self.assertRaises(route.RouteError):
                route.codex_route("gpt-7 astra")

    def test_malformed_catalogs_fail_with_route_errors(self):
        for catalog in ('[]', '{}', '{"models":[null]}', '{"models":"invalid"}',
                        '{"models":[{"slug":"gpt-6-astra","visibility":"list","supported_reasoning_levels":null}]}'):
            with patch.object(route, "run_catalog", return_value=catalog):
                with self.assertRaises(route.RouteError):
                    route.codex_route("astra")
            with patch.object(preflight, "run", return_value=catalog):
                with self.assertRaises(preflight.CheckError):
                    self.check("codex", "gpt-6-astra", "high")

    def test_no_astra_fallback(self):
        with patch.object(route, "run_catalog", return_value='{"models":[]}'):
            with self.assertRaises(route.RouteError):
                route.codex_route("default")

    def test_fast_requires_live_tier_and_explicit_request(self):
        with patch.object(route, "run_catalog", return_value=codex_catalog()):
            with self.assertRaisesRegex(route.RouteError, "does not support fast"):
                route.codex_route("astra high fast")
        with patch.object(route, "run_catalog", return_value=codex_catalog(fast=True)):
            self.assertFalse(route.codex_route("astra")["fast"])
            result = route.codex_route("astra high fast")
            self.assertEqual(result["service_tier"], "live-fast")
            self.assertIn('service_tier="live-fast"', result["argv"])

    def test_normal_route_overrides_inherited_priority(self):
        with patch.object(route, "run_catalog", return_value=codex_catalog(fast=True)):
            result = route.codex_route("default")
        self.assertIn('service_tier="default"', result["argv"])
        self.assertNotIn('service_tier="priority"', result["argv"])
        self.assertEqual(result["service_tier"], "default")

    def test_cursor_fable_versions_and_exact_ids(self):
        with patch.object(route, "run_catalog", return_value=CURSOR):
            for phrase, model in (
                ("fable 5 high", "claude-fable-5-high"),
                ("fable 5.1 high", "claude-fable-5-1-high"),
                ("claude-fable-5-1-high", "claude-fable-5-1-high"),
                ("fable 5.1 thinking high", "claude-fable-5-1-thinking-high"),
                ("fable 5.1 max", "claude-fable-5-1-max"),
            ):
                self.assertEqual(route.cursor_route(phrase)["model"], model)
            for phrase in ("astra", "gpt-6 astra", "fable 5.1 fast"):
                with self.assertRaises(route.RouteError):
                    route.cursor_route(phrase)

    def test_cursor_only_accepts_astra_if_listed(self):
        with patch.object(route, "run_catalog", return_value=CURSOR + "gpt-6-astra - GPT-6 Astra\n"):
            self.assertEqual(route.cursor_route("astra")["model"], "gpt-6-astra")

    def test_claude_fable_alias_and_full_version(self):
        with patch.object(route, "run_catalog", side_effect=claude_read):
            for phrase, model in (("fable high", "claude-fable-5-1"),
                                  ("fable 5.1 high", "claude-fable-5-1"),
                                  ("claude-fable-5-1 high", "claude-fable-5-1")):
                self.assertEqual(route.claude_route(phrase)["argv"], ["--model", model, "--effort", "high"])
            for phrase in ("fable 5", "fable ultra", "fable fast", "not-a-model"):
                with self.assertRaises(route.RouteError):
                    route.claude_route(phrase)
        # Help still says 5. The initialization response, not its examples,
        # controls both aliases and full IDs.
        with patch.object(route, "run_catalog", side_effect=claude_read) as read:
            self.assertEqual(route.claude_route("fable")["model"], "claude-fable-5-1")
            request = json.loads(read.call_args.kwargs["input_text"])
            self.assertEqual(request["type"], "control_request")
            self.assertEqual(request["request"], {"subtype": "initialize"})
            self.assertIn("--safe-mode", read.call_args.args[0])
            self.assertIn("--no-session-persistence", read.call_args.args[0])

    def test_claude_unavailable_catalog_never_uses_help_as_allowlist(self):
        for output in ('{}', 'invalid', CLAUDE_CATALOG.replace('lantern-model-catalog', 'wrong-id'),
                       CLAUDE_CATALOG.replace('"success"', '"error"')):
            with patch.object(route, "run_catalog", side_effect=[CLAUDE_HELP, output]):
                with self.assertRaises(route.RouteError):
                    route.claude_route("fable")

    def test_claude_model_specific_efforts(self):
        with patch.object(route, "run_catalog", side_effect=claude_read):
            with self.assertRaises(route.RouteError):
                route.claude_route("sonnet max")

    def test_claude_catalog_normalizes_badged_opus_identity(self):
        badged_catalog = claude_catalog_with_badged_opus()

        def badged_read(command, *, input_text=None, **_):
            if command == ["claude", "--help"]:
                return CLAUDE_HELP
            return badged_catalog

        with patch.object(route, "run_catalog", side_effect=badged_read):
            # The catalog only lists "opus[1m]" / "claude-opus-5[1m]", but the
            # bare phrase and exact bare model id must still resolve to it.
            for phrase in ("opus high", "claude-opus-5 high"):
                result = route.claude_route(phrase)
                self.assertEqual(result["model"], "claude-opus-5[1m]")
                self.assertEqual(result["argv"], ["--model", "claude-opus-5[1m]", "--effort", "high"])

        def badged_run(command, *, input_text=None, **_):
            if command == ["claude", "/usage", "-p", "--output-format", "json"]:
                return json.dumps({"result": "Current session: 0% used"})
            return badged_read(command, input_text=input_text)

        with patch.object(preflight, "run", side_effect=badged_run):
            code, result = self.check("claude", "claude-opus-5", "high")
            self.assertEqual(code, 0)
            self.assertTrue(result["available"])
            code, result = self.check("claude", "opus", "high")
            self.assertEqual(code, 0)
            self.assertTrue(result["available"])


    def check(self, kind, model, effort):
        output = io.StringIO()
        with redirect_stdout(output):
            code = preflight.check(kind, model, effort)
        return code, json.loads(output.getvalue())

    def test_codex_preflight_effort(self):
        with patch.object(preflight, "run", return_value=codex_catalog()):
            self.assertEqual(self.check("codex", "gpt-6-astra", "ultra")[0], 0)
            self.assertEqual(self.check("codex", "gpt-6-astra", "none")[0], 3)
            self.assertEqual(self.check("codex", "gpt-6-invented", "high")[0], 3)

    def test_fable_51_quota_and_substitute(self):
        def run(command, *, input_text=None, **_):
            if command != ["claude", "/usage", "-p", "--output-format", "json"]:
                return claude_read(command, input_text=input_text)
            return json.dumps({"result": "Current session: 0% used\nCurrent week (Fable 5.1): 100% used"})
        with patch.object(preflight, "run", side_effect=run):
            for model in ("fable", "claude-fable-5-1"):
                code, result = self.check("claude", model, "high")
                self.assertEqual(code, 3)
                self.assertIn("Fable 5.1", result["reason"])
                self.assertEqual(result["substitute"]["model"], "opus")
            self.assertEqual(self.check("claude", "opus", "high")[0], 0)

    def test_claude_login_and_usage_preflight(self):
        cost = json.dumps({"result": "Total cost: $0.00\nUsage: 0 input, 0 output"})
        cost_only = json.dumps({"result": "Total cost: $0.00"})
        # note is a substring of quota_note. None means the seat has no note.
        cases = (
            ("oauth-token", cost, 0, "unknown", None),
            ("none", cost_only, 2, "not logged in", None),
            ("login-source", json.dumps({"result": "Current session: 0% used"}), 0, None, None),
            ("login-source", json.dumps({"result": "Current session: 100% used"}), 3, "100% used", None),
            ("login-source", json.dumps({"result": "Current week (all models): 101% used\nCurrent session: 100% used"}),
             3, "Current session is 100% used", None),
            (None, cost_only, 0, "unknown", "unrecognized text"),
            ("", cost_only, 0, "unknown", "unrecognized text"),
            ("   ", cost, 0, "unknown", None),
            (True, cost, 0, "unknown", None),
            (7, cost, 0, "unknown", None),
            (["token"], cost, 0, "unknown", None),
            ({"status": "logged-out"}, cost, 0, "unknown", None),
            (" NONE ", cost, 2, "not logged in", None),
            ("CLAUDE_CODE_OAUTH_TOKEN", json.dumps({"result": "Failed to retrieve usage"}), 0, "unknown", "unrecognized text"),
            ("CLAUDE_CODE_OAUTH_TOKEN", json.dumps({"result": "unparseable"}), 0, "unknown", "unrecognized text"),
            ("CLAUDE_CODE_OAUTH_TOKEN", json.dumps({"result": ""}), 0, "unknown", "unrecognized text"),
            ("CLAUDE_CODE_OAUTH_TOKEN", json.dumps({"result": "Total cost: $0.00\nUsage: 0 input, 0 output", "is_error": True}), 0, "unknown", "reported an error"),
            ("CLAUDE_CODE_OAUTH_TOKEN", json.dumps({"result": "Total cost: $0.00\nUsage: 0 input, 0 output", "is_error": "false"}), 0, "unknown", "error flag is not boolean"),
            ("CLAUDE_CODE_OAUTH_TOKEN", json.dumps({"result": "Total cost: $0.00\nUsage: 0 input, 0 output", "subtype": "error_during_execution"}), 0, "unknown", "unsuccessful result"),
            ("CLAUDE_CODE_OAUTH_TOKEN", json.dumps({"result": "Authentication failed: token expired\nTotal cost: $0.00\nUsage: 0 input, 0 output"}), 0, "unknown", "unrecognized text"),
            ("CLAUDE_CODE_OAUTH_TOKEN", json.dumps({"result": "Total cost: $0.00\nUsage: 0 input, 0 output, malformed data"}), 0, "unknown", "unrecognized text"),
            ("CLAUDE_CODE_OAUTH_TOKEN", json.dumps({"result": "Total cost: $0.00\nUsage: 0 input, 0 output", "subtype": "success", "is_error": False}), 0, "unknown", None),
            (None, json.dumps({"result": "Current session: 0% used"}), 0, None, None),
            ("oauth-token", "unparseable", 0, "unknown", "unparseable JSON"),
            ("oauth-token", json.dumps({"result": None}), 0, "unknown", "result is not text"),
        )
        for token_source, usage, expected_code, expected, note in cases:
            with self.subTest(token_source=token_source, usage=usage):
                catalog = json.loads(CLAUDE_CATALOG)
                if token_source is None:
                    catalog["response"]["response"].pop("account", None)
                else:
                    catalog["response"]["response"]["account"] = {"tokenSource": token_source}

                def run(command, *, input_text=None, catalog=catalog, usage=usage, **_):
                    if command == ["claude", "--help"]:
                        return CLAUDE_HELP
                    if command == ["claude", "/usage", "-p", "--output-format", "json"]:
                        return usage
                    if command == ["agent", "--list-models"]:
                        return "gpt-5.6-sol-high-fast - GPT Sol\n"
                    return json.dumps(catalog)

                with patch.object(preflight, "run", side_effect=run):
                    if expected_code == 2:
                        with self.assertRaises(preflight.CheckError) as raised:
                            self.check("claude", "opus", "high")
                        self.assertIn(expected, str(raised.exception))
                        continue
                    code, payload = self.check("claude", "opus", "high")
                    self.assertEqual(code, expected_code)
                    if expected_code == 3:
                        self.assertIn(expected, payload["reason"])
                        self.assertEqual(payload["quota"], "unavailable")
                        self.assertNotIn("quota_note", payload)
                    elif expected is None:
                        self.assertTrue(payload["available"])
                        self.assertEqual(payload["quota"], "available")
                        self.assertNotIn("quota_note", payload)
                    else:
                        self.assertTrue(payload["available"])
                        self.assertEqual(payload["quota"], expected)
                        if note:
                            self.assertIn(note, payload["quota_note"])
                        else:
                            self.assertNotIn("quota_note", payload)
                        self.assertEqual(self.check("claude", "sonnet", "max")[0], 3)
                        unavailable_code, unavailable = self.check("claude", "invented", "high")
                        self.assertEqual(unavailable_code, 3)
                        self.assertNotIn("quota", unavailable)

    def claude_run(self, usage):
        def run(command, *, input_text=None, stdout_via_file=False, timeout=30, usage=usage, **_):
            if command == ["claude", "/usage", "-p", "--output-format", "json"]:
                self.usage_timeout = timeout
                if isinstance(usage, BaseException):
                    raise usage
                return usage
            if command == ["claude", "--help"]:
                return CLAUDE_HELP
            if command[0] == "agent":
                if getattr(self, "cursor_error", None):
                    raise self.cursor_error
                return "gpt-5.6-sol-high-fast - GPT Sol\n"
            return CLAUDE_CATALOG
        return run

    def test_claude_usage_timeout_seats_with_unknown_quota(self):
        expired = subprocess.TimeoutExpired(["claude", "/usage"], 10)
        failure = preflight.CheckError("availability check failed: claude (timed out)")
        failure.__cause__ = expired
        self.cursor_error = None
        with patch.object(preflight, "run", side_effect=self.claude_run(failure)):
            code, payload = self.check("claude", "opus", "high")
        self.assertEqual(self.usage_timeout, 10)
        self.assertEqual(code, 0)
        self.assertTrue(payload["available"])
        self.assertEqual(payload["quota"], "unknown")
        self.assertEqual(payload["quota_note"], "usage read timed out after 10s")
        self.assertNotIn("substitute", payload)

    def test_run_timeout_argument_reaches_the_child(self):
        completed = subprocess.CompletedProcess(["claude"], 0, stdout="ok", stderr="")
        with patch.object(preflight.shutil, "which", return_value="claude"), \
                patch.object(preflight.subprocess, "run", return_value=completed) as called:
            self.assertEqual(preflight.run(["claude", "--version"]), "ok")
            self.assertEqual(called.call_args.kwargs["timeout"], 30)
            self.assertEqual(preflight.run(["claude", "/usage"], timeout=10), "ok")
            self.assertEqual(called.call_args.kwargs["timeout"], 10)
        with patch.object(preflight.shutil, "which", return_value="claude"), \
                patch.object(preflight.subprocess, "run", side_effect=subprocess.TimeoutExpired(["claude"], 10)):
            with self.assertRaises(preflight.CheckError) as raised:
                preflight.run(["claude", "/usage"], timeout=10)
        self.assertIsInstance(raised.exception.__cause__, subprocess.TimeoutExpired)
        self.assertEqual(preflight.usage_problem_note(raised.exception), "usage read timed out after 10s")

    def test_claude_usage_error_or_garbage_seats_with_unknown_quota(self):
        nonzero = preflight.CheckError("availability check failed: claude (exit 1)")
        nonzero.__cause__ = subprocess.CalledProcessError(1, ["claude", "/usage"])
        samples = (
            ("nonzero", nonzero, "usage read exited nonzero"),
            ("garbage-json", "not json", "usage read returned unparseable JSON"),
            ("error-flag", json.dumps({"result": "Current session: 100% used", "is_error": True}), "usage read reported an error"),
            ("unrecognized", json.dumps({"result": "hello from claude"}), "usage read returned unrecognized text"),
            ("out-of-range week", json.dumps({"result": "Current week (all models): 101% used · day 6 of 7"}),
             "usage read returned unrecognized text"),
            ("partly invalid", json.dumps({"result": "Current session: 12% used\nCurrent week (all models): 101% used"}),
             "usage read returned unrecognized text"),
        )
        self.cursor_error = None
        for label, usage, note in samples:
            with self.subTest(label=label):
                with patch.object(preflight, "run", side_effect=self.claude_run(usage)):
                    code, payload = self.check("claude", "opus", "high")
                self.assertEqual(code, 0)
                self.assertTrue(payload["available"])
                self.assertEqual(payload["quota"], "unknown")
                self.assertEqual(payload["quota_note"], note)

    def test_claude_exhausted_week_with_day_count(self):
        usage = json.dumps({"result": "Current session: 12% used\n"
                            "Current week (all models): 100% used · day 6 of 7 · resets Dec 25 at 6am (UTC)"})
        with patch.object(preflight, "run", side_effect=self.claude_run(usage)):
            code, payload = self.check("claude", "claude-fable-5-1", "high")
        self.assertEqual((code, payload["available"], payload["quota"]), (3, False, "unavailable"))
        self.assertIn("Dec 25 at 6am (UTC)", payload["reason"])

    def test_claude_exhausted_decimal_week_with_day_count(self):
        usage = json.dumps({"result": "Current session: 12% used\n"
                            "Current week (all models): 100.0% used · day 6 of 7"})
        with patch.object(preflight, "run", side_effect=self.claude_run(usage)):
            code, payload = self.check("claude", "claude-fable-5-1", "high")
        self.assertEqual((code, payload["available"], payload["quota"]), (3, False, "unavailable"))
        self.assertIn("Current week (all models) is 100% used", payload["reason"])

    def test_claude_exhausted_session_without_reset_on_crlf(self):
        usage = json.dumps({"result": "Current session: 100% used\r\nCurrent week (all models): 20% used\r\n"
                            "Current week (Fable): 10% used"})
        with patch.object(preflight, "run", side_effect=self.claude_run(usage)):
            code, payload = self.check("claude", "claude-fable-5-1", "high")
        self.assertEqual((code, payload["available"], payload["quota"]), (3, False, "unavailable"))

    def test_claude_exhausted_bucket_keeps_substitute(self):
        usage = json.dumps({
            "result": "Current session: 12% used\nCurrent week (Fable): 100% used - resets Aug 23 at 4:59am",
        })
        self.cursor_error = None
        with patch.object(preflight, "run", side_effect=self.claude_run(usage)):
            code, payload = self.check("claude", "fable", "high")
        self.assertEqual(code, 3)
        self.assertFalse(payload["available"])
        self.assertEqual(payload["quota"], "unavailable")
        self.assertIn("Current week (Fable) is 100% used", payload["reason"])
        self.assertIn("resets Aug 23 at 4:59am", payload["reason"])
        self.assertEqual(payload["substitute"]["kind"], "claude")
        self.assertEqual(payload["substitute"]["model"], "opus")
        self.assertEqual(payload["substitute"]["effort"], "xhigh")

    def test_claude_catalog_miss_names_a_substitute(self):
        self.cursor_error = None
        with patch.object(preflight, "run", side_effect=self.claude_run(json.dumps({"result": "Current session: 0% used"}))):
            code, payload = self.check("claude", "haiku", "high")
        self.assertEqual(code, 3)
        self.assertFalse(payload["available"])
        self.assertIn("absent from the Claude initialization catalog", payload["reason"])
        self.assertEqual(payload["substitute"]["kind"], "cursor")
        self.assertEqual(payload["substitute"]["model"], "gpt-5.6-sol-high-fast")
        self.assertNotIn("quota", payload)

    def test_claude_catalog_miss_without_cursor_cli(self):
        self.cursor_error = preflight.CheckError("availability check failed: agent command not found")
        with patch.object(preflight, "run", side_effect=self.claude_run(json.dumps({"result": "Current session: 0% used"}))):
            code, payload = self.check("claude", "haiku", "high")
        self.assertEqual(code, 3)
        self.assertFalse(payload["available"])
        self.assertIn("absent from the Claude initialization catalog", payload["reason"])
        self.assertIsNone(payload["substitute"])

    def test_claude_catalog_keeps_optional_account_metadata_optional(self):
        for account in (None, {}, {"tokenSource": None}, {"tokenSource": True}, "invalid"):
            with self.subTest(account=account):
                catalog = json.loads(CLAUDE_CATALOG)
                catalog["response"]["response"]["account"] = account
                def run(command, *, input_text=None, **_):
                    if command == ["claude", "--help"]:
                        return CLAUDE_HELP
                    if command == ["claude", "/usage", "-p", "--output-format", "json"]:
                        return json.dumps({"result": "Current session: 0% used"})
                    return json.dumps(catalog)
                self.assertIn("opus", route.claude_model_catalog(run))
                with patch.object(preflight, "run", side_effect=run):
                    self.assertEqual(preflight.claude_capabilities()[1], None)
                    self.assertEqual(self.check("claude", "opus", "high")[0], 0)

    def test_claude_cost_view_requires_successful_structured_text(self):
        result = "\n".join(("Total cost:            $0.0000", "Total duration (API):  0s",
                            "Total duration (wall): 4s", "Total code changes:    0 lines added, 0 lines removed",
                            "Usage:                 0 input, 0 output, 0 cache read, 0 cache write"))
        self.assertTrue(preflight.claude_cost_usage(result))
        self.assertTrue(preflight.claude_cost_usage(result.replace("$0.0000", "$0.0000 at your organization's configured rates")))
        for invalid in ("", "Total cost: $0.00", "Usage: 0 input, 0 output", "Failed to retrieve usage",
                        result + "\nAPI Error: authentication failed",
                        "Authentication failed: token expired\n" + result,
                        result + ", malformed data", result + "\nUsage: 0 input, 0 output",
                        result.replace("Total duration (API):  0s", "Total duration (API): error")):
            self.assertFalse(preflight.claude_cost_usage(invalid))

    def test_claude_cost_view_accepts_estimated_cost_label(self):
        # Claude Code 2.1.339 renamed the first line from "Total cost:" to "Estimated cost:".
        result = "\n".join(("Estimated cost:        $0.0000", "Total duration (API):  0s",
                            "Total duration (wall): 4s", "Total code changes:    0 lines added, 0 lines removed",
                            "Usage:                 0 input, 0 output, 0 cache read, 0 cache write"))
        self.assertTrue(preflight.claude_cost_usage(result))
        with patch.object(preflight, "claude_capabilities", return_value=({"opus": ("claude-opus-5", {"high"})}, "CLAUDE_CODE_OAUTH_TOKEN")), \
                patch.object(preflight, "run", return_value=json.dumps({"result": result, "subtype": "success", "is_error": False})):
            code, payload = self.check("claude", "opus", "high")
            self.assertEqual(code, 0)
            self.assertEqual(payload["quota"], "unknown")
        for invalid in ("Estimated cost: $0.00", "Failed to retrieve usage\n" + result,
                        "Authentication failed: token expired\n" + result,
                        result + "\nEstimated cost:        $0.0000",
                        result.replace("$0.0000", "free")):
            self.assertFalse(preflight.claude_cost_usage(invalid))

    def test_claude_cost_view_supports_documented_model_breakdown(self):
        # Claude Code costs guide: https://code.claude.com/docs/en/costs
        result = "\n".join(("Total cost: $0.55", "Total duration (API): 6m 20s",
                            "Total duration (wall): 6h 33m 10s",
                            "Total code changes: 0 lines added, 0 lines removed", "Usage by model:",
                            "claude-sonnet-4-6: 1.2k input, 5.3k output, 940.0k cache read, 50.0k cache write ($0.55)"))
        self.assertTrue(preflight.claude_cost_usage(result))
        self.assertTrue(preflight.claude_cost_usage(result + "\nclaude-opus-5: 20 input, 30 output ($0.01)"))
        self.assertTrue(preflight.claude_cost_usage(result + "\nus.anthropic.claude-opus-v1:0: 20 input, 30 output ($0.01)"))
        with patch.object(preflight, "claude_capabilities", return_value=({"opus": ("claude-opus-5", {"high"})}, "CLAUDE_CODE_OAUTH_TOKEN")), \
                patch.object(preflight, "run", return_value=json.dumps({"result": result, "subtype": "success", "is_error": False})):
            code, payload = self.check("claude", "opus", "high")
            self.assertEqual(code, 0)
            self.assertEqual(payload["quota"], "unknown")
        for invalid in ("Authentication failed: token expired\n" + result,
                        result + ", malformed data", result + "\nUsage by model:",
                        result + "\n" + result.splitlines()[-1],
                        "\n".join(result.splitlines()[:-1]), result + "\nUsage: 0 input, 0 output",
                        result.replace("1.2k input", "bad input")):
            self.assertFalse(preflight.claude_cost_usage(invalid))
        for index in (0, 1, 2, 3):
            incomplete = "\n".join(line for i, line in enumerate(result.splitlines()) if i != index)
            self.assertFalse(preflight.claude_cost_usage(incomplete))

    def test_claude_cost_view_supports_optional_prompt_cache_summary(self):
        result = "\n".join(("Total cost: $0.55", "Total duration (API): 6m 20s",
                            "Total duration (wall): 6h 33m 10s",
                            "Total code changes: 0 lines added, 0 lines removed", "Usage by model:",
                            "claude-sonnet-4-6: 1.2k input, 5.3k output, 940.0k cache read, 50.0k cache write ($0.55)"))
        cache = "Prompt cache (main): 14 requests · 91% of input tokens from cache · 2 misses (last 6m 10s ago, 310.2k tokens re-cached) · warm (1h TTL, last activity 40s ago)"
        for line in (cache, cache.replace(" · warm", " · 1 expected rebuild (compaction or tool-result clearing) · warm"),
                     cache.replace(" · warm", "\n· warm"),
                     cache.replace("tokens re-cached)", "tokens re-cached, likely cause: tool definitions changed)"),
                     cache.replace("2 misses (last 6m 10s ago, 310.2k tokens re-cached)", "no misses"),
                     cache.replace("last 6m 10s ago,", "last 6m 10s ago \u2014 likely cause: tool definitions changed (+3/-0),"),
                     cache.replace("warm (1h TTL, last activity 40s ago)", "cold \u2014 idle 2h 40s, next turn re-caches ~310.2k tokens"),
                     cache.replace("warm (1h TTL, last activity 40s ago)", "cold \u2014 idle 2h 40s, next turn re-caches the compacted prompt"),
                     "Prompt cache (main): 0 requests · 0% of input tokens from cache · 0 misses · no prompt caching reported by the API"):
            self.assertTrue(preflight.claude_cost_usage(result + "\n" + line))
        for line in ("Prompt cache (main): Authentication failed", cache + " malformed data", cache + "\n" + cache,
                     cache.replace("40s ago)", "40s ago, API Error: authentication failed)"),
                     cache.replace("40s ago)", "40s ago, malformed data)"),
                     cache.replace("last 6m 10s ago", "last bad time"),
                     cache.replace("last 6m 10s ago, 310.2k tokens re-cached", "last 6m 10s ago \u2014 likely cause: tool definitions changed (+3/-0), 310.2k tokens re-cached, likely cause: session compaction"),
                     cache.replace("last 6m 10s ago, 310.2k tokens re-cached", "last 6m 10s ago \u2014 likely cause: tool definitions changed, 99 tokens re-cached, 310.2k tokens re-cached"),
                     cache.replace("tokens re-cached)", "tokens re-cached, API Error: authentication failed)"),
                     cache.replace(" · warm", " · 1 expected rebuild (Authentication failed) · warm")):
            self.assertFalse(preflight.claude_cost_usage(result + "\n" + line))
        empty = "Prompt cache (main): 0 requests · 0% of input tokens from cache · no misses · no prompt caching reported by the API"
        self.assertTrue(preflight.claude_cost_usage(result + "\n" + empty))

    def test_claude_help_uses_regular_file_when_pipe_truncates(self):
        script = "\n".join((
            "import os, stat, sys",
            "from pathlib import Path",
            "here = Path(__file__).resolve().parent",
            "if sys.argv[1:] == ['--help']:",
            "    if os.environ.get('FAKE_CLAUDE_FAIL_HELP') == '1':",
            "        raise SystemExit(2)",
            "    prefix = 'Usage: claude [options]\\n  --effort <level>  Effort level (low, medium, high, xhigh, max)\\n'",
            "    padding = ''.join(",
            "        f'  --option-{index:04d} <value>  Option description text for flag padding\\n'",
            "        for index in range(290)",
            "    )",
            "    suffix = (",
            "        \"  --model <model>   Use 'fable', 'opus', or 'sonnet', or 'claude-fable-5-1'.\\n\"",
            "        \"  -n, --name <name> A name such as 'not-a-model'\\n\"",
            "    )",
            "    full = (prefix + padding + suffix).encode('utf-8')",
            "    once = os.environ.get('FAKE_CLAUDE_TRUNCATE_ONCE')",
            "    if once and not Path(once).exists():",
            "        Path(once).write_text('1', encoding='utf-8')",
            "        data = full[:8190]",
            "    else:",
            "        data = full if stat.S_ISREG(os.fstat(1).st_mode) else full[:8190]",
            "    sys.stdout.buffer.write(data)",
            "    sys.stdout.buffer.flush()",
            "    raise SystemExit(0)",
            "if '--input-format' in sys.argv:",
            "    _ = sys.stdin.readline()",
            "    sys.stdout.write((here / 'claude-models.json').read_text(encoding='utf-8'))",
            "    raise SystemExit(0)",
            "if sys.argv[1:] == ['/usage', '-p', '--output-format', 'json']:",
            "    sys.stdout.write('{\"result\":\"Current session: 0% used\"}\\n')",
            "    raise SystemExit(0)",
            "raise SystemExit(2)",
        ))
        with tempfile.TemporaryDirectory() as root:
            bin_dir = Path(root) / "bin"
            tmp_dir = Path(root) / "tmp"
            bin_dir.mkdir()
            tmp_dir.mkdir()
            (bin_dir / "fake_claude.py").write_text(script, encoding="utf-8")
            (bin_dir / "claude-models.json").write_text(CLAUDE_CATALOG, encoding="utf-8")
            if os.name == "nt":
                (bin_dir / "claude.cmd").write_text(
                    '@echo off\r\n"%FAKE_CLAUDE_PYTHON%" "%~dp0fake_claude.py" %*\r\n',
                    encoding="utf-8",
                )
            else:
                posix_shim = bin_dir / "claude"
                posix_shim.write_text(
                    '#!/bin/sh\nexec "$FAKE_CLAUDE_PYTHON" "$(dirname "$0")/fake_claude.py" "$@"\n',
                    encoding="utf-8",
                )
                posix_shim.chmod(0o755)
            env = {
                "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                "FAKE_CLAUDE_PYTHON": sys.executable,
            }
            with patch.dict(os.environ, env), patch.object(tempfile, "tempdir", str(tmp_dir)):
                piped = subprocess.run(
                    [sys.executable, str(bin_dir / "fake_claude.py"), "--help"],
                    check=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                self.assertEqual(len(piped.stdout), 8190)
                self.assertNotIn(b"--model", piped.stdout)

                routed = route.claude_route("opus high")
                self.assertEqual(routed["model"], "claude-opus-5")
                self.assertEqual(routed["argv"], ["--model", "claude-opus-5", "--effort", "high"])
                self.assertEqual(list(tmp_dir.iterdir()), [])

                code, checked = self.check("claude", "opus", "high")
                self.assertEqual(code, 0)
                self.assertTrue(checked["available"])
                self.assertEqual(list(tmp_dir.iterdir()), [])

                once_marker = Path(root) / "truncated-once"
                with patch.dict(os.environ, {"FAKE_CLAUDE_TRUNCATE_ONCE": str(once_marker)}):
                    retried = route.claude_route("opus high")
                self.assertEqual(retried["model"], "claude-opus-5")
                self.assertTrue(once_marker.exists())
                self.assertEqual(list(tmp_dir.iterdir()), [])

                with patch.dict(os.environ, {"FAKE_CLAUDE_FAIL_HELP": "1"}):
                    with self.assertRaisesRegex(route.RouteError, "catalog unavailable: claude"):
                        route.claude_route("opus high")
                    self.assertEqual(list(tmp_dir.iterdir()), [])
                    with self.assertRaisesRegex(preflight.CheckError, "availability check failed: claude"):
                        self.check("claude", "opus", "high")
                    self.assertEqual(list(tmp_dir.iterdir()), [])

    def test_claude_help_retries_truncated_output(self):
        truncated_model = (
            "Usage: claude [options]\n"
            "  --effort <level>  Effort level (low, medium, high, xhigh, max)\n"
            + "".join(f"  --flag-{index:03d} <v>\n" for index in range(400))
        )
        truncated_effort = (
            "Usage: claude [options]\n"
            "  --model <model>   Use 'fable', 'opus', or 'sonnet', or 'claude-fable-5-1'.\n"
        )

        route_replies = iter([truncated_model, CLAUDE_HELP])
        route_file_flags = []

        def route_read(command, *, input_text=None, stdout_via_file=False):
            route_file_flags.append((command[1], stdout_via_file))
            if command == ["claude", "--help"]:
                return next(route_replies)
            return CLAUDE_CATALOG

        with patch.object(route, "run_catalog", side_effect=route_read):
            result = route.claude_route("opus high")
            self.assertEqual(result["argv"], ["--model", "claude-opus-5", "--effort", "high"])
        self.assertEqual(
            route_file_flags,
            [("--help", True), ("--help", True), ("--safe-mode", False)],
        )

        preflight_replies = iter([truncated_effort, truncated_model, CLAUDE_HELP])

        def preflight_read(command, *, input_text=None, stdout_via_file=False, **_):
            if command == ["claude", "--help"]:
                self.assertTrue(stdout_via_file)
                return next(preflight_replies)
            self.assertFalse(stdout_via_file)
            if command == ["claude", "/usage", "-p", "--output-format", "json"]:
                return json.dumps({"result": "Current session: 0% used"})
            return CLAUDE_CATALOG

        with patch.object(preflight, "run", side_effect=preflight_read):
            code, payload = self.check("claude", "opus", "high")
            self.assertEqual(code, 0)
            self.assertTrue(payload["available"])

        direct_replies = iter([truncated_model, CLAUDE_HELP])

        def plain_run(command, *, input_text=None, stdout_via_file=False):
            if command == ["claude", "--help"]:
                self.assertTrue(stdout_via_file)
                return next(direct_replies)
            return CLAUDE_CATALOG

        catalog = route.claude_model_catalog(plain_run)
        self.assertEqual(catalog["opus"][0], "claude-opus-5")

    def test_claude_help_stops_after_max_truncated_attempts(self):
        truncated_model = (
            "Usage: claude [options]\n"
            "  --effort <level>  Effort level (low, medium, high, xhigh, max)\n"
        )
        truncated_effort = (
            "Usage: claude [options]\n"
            "  --model <model>   Use 'fable', 'opus', or 'sonnet'.\n"
        )
        for label, truncated, expected in (
            ("no_model", truncated_model, "Claude help has no model choices"),
            ("no_effort", truncated_effort, "Claude help has no effort choices"),
        ):
            with self.subTest(case=label):
                attempts = 0

                def always_truncated(command, *, input_text=None, stdout_via_file=False, text=truncated):
                    nonlocal attempts
                    if command == ["claude", "--help"]:
                        attempts += 1
                        return text
                    return CLAUDE_CATALOG

                with patch.object(route, "run_catalog", side_effect=always_truncated):
                    with self.assertRaisesRegex(route.RouteError, expected):
                        route.claude_route("opus high")
                self.assertEqual(attempts, 3)

                with patch.object(preflight, "run", side_effect=always_truncated):
                    with self.assertRaisesRegex(preflight.CheckError, expected):
                        self.check("claude", "opus", "high")
                self.assertEqual(attempts, 6)

    def test_claude_help_does_not_retry_other_parse_errors(self):
        malformed_help = (
            "  --effort <level>  Effort level (none)\n"
            "  --model <model>   Use a model without quoted aliases.\n"
        )
        attempts = 0

        def unparseable_help(command, *, input_text=None, stdout_via_file=False):
            nonlocal attempts
            if command == ["claude", "--help"]:
                attempts += 1
                return malformed_help
            return CLAUDE_CATALOG

        with patch.object(route, "run_catalog", side_effect=unparseable_help):
            with self.assertRaisesRegex(
                route.RouteError, "Claude returned unparseable model or effort choices"
            ):
                route.claude_route("opus high")
        self.assertEqual(attempts, 1)

        with patch.object(preflight, "run", side_effect=unparseable_help):
            with self.assertRaisesRegex(
                preflight.CheckError, "Claude returned unparseable model or effort choices"
            ):
                self.check("claude", "opus", "high")
        self.assertEqual(attempts, 2)

    def test_capture_to_file_ignores_unlink_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(tempfile, "tempdir", tmp), patch.object(
                os, "unlink", side_effect=PermissionError("locked")
            ) as unlink:
                self.assertEqual(
                    route.model_catalog.capture_to_file(lambda handle: handle.write(b"ok")),
                    "ok",
                )
                with self.assertRaises(subprocess.TimeoutExpired):
                    route.model_catalog.capture_to_file(
                        lambda _handle: (_ for _ in ()).throw(
                            subprocess.TimeoutExpired("claude", 30)
                        )
                    )
                self.assertEqual(unlink.call_count, 2)

if __name__ == "__main__":
    unittest.main()
