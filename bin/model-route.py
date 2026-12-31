#!/usr/bin/env python3
"""Resolve a spoken model phrase against an installed CLI catalog."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys

from dataclasses import dataclass

import model_catalog
from model_catalog import claude_model_catalog, model_words


EFFORT_ALIASES = {
    "none": "none",
    "minimal": "minimal",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "extra-high": "xhigh",
    "max": "max",
    "ultra": "ultra",
}
CODEX_EFFORT_ALIASES = {
    **EFFORT_ALIASES,
    "persistent": "persistent",
}
STOP_WORDS = {"model", "use", "with", "please", "the"}
PROVIDER_WORDS = {"gpt", "codex", "cursor", "claude"}


class RouteError(RuntimeError):
    pass


@dataclass(frozen=True)
class ParsedPhrase:
    terms: tuple[str, ...]
    effort: str | None
    fast: bool


def fail(message: str) -> None:
    raise RouteError(message)


def run_catalog(
    command: list[str], *, input_text: str | None = None, stdout_via_file: bool = False
) -> str:
    command_name = command[0]
    executable = shutil.which(command_name)
    if executable is None and command_name == "agent":
        command_name = "cursor-agent"
        executable = shutil.which(command_name)
    if os.name == "nt" and executable is not None:
        suffix = os.path.splitext(executable)[1].lower()
        if suffix not in {".exe", ".com", ".cmd", ".bat"}:
            executable = next(
                (
                    candidate
                    for extension in (".exe", ".com", ".cmd", ".bat")
                    if (candidate := shutil.which(f"{command_name}{extension}")) is not None
                ),
                executable,
            )
    if executable is None:
        fail(f"catalog unavailable: {command_name} (command not found)")
    process_command = [executable, *command[1:]]
    if os.name == "nt" and executable.lower().endswith((".cmd", ".bat")):
        command_line = subprocess.list2cmdline(process_command)
        process_command = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", command_line]

    def invoke(stdout):
        return subprocess.run(
            process_command,
            check=True,
            input=input_text,
            stdout=stdout,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )

    try:
        if stdout_via_file:
            return model_catalog.capture_to_file(invoke)
        return invoke(subprocess.PIPE).stdout
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        fail(f"catalog unavailable: {command_name} ({error})")


def words(value: str) -> list[str]:
    value = value.lower().replace("extra high", "xhigh").replace("extra-high", "xhigh")
    return model_words(value)


def parse_phrase(
    value: str, *, keep_effort: bool, effort_aliases: dict[str, str] = EFFORT_ALIASES
) -> ParsedPhrase:
    tokens = words(value)
    efforts = [effort_aliases[token] for token in tokens if token in effort_aliases]
    if len(set(efforts)) > 1:
        fail("model phrase has more than one effort")
    effort = efforts[0] if efforts else None
    fast = "fast" in tokens
    omitted = set(STOP_WORDS)
    if not keep_effort:
        omitted.update(effort_aliases)
        omitted.add("fast")
    terms = tuple(token for token in tokens if token not in omitted)
    if not terms:
        fail("model phrase does not name a model family")
    return ParsedPhrase(terms=terms, effort=effort, fast=fast)


def candidate_tokens(*values: str) -> set[str]:
    return {token for value in values for token in words(value)}


def choose(candidates: list[tuple[str, set[str]]], terms: tuple[str, ...]) -> str:
    requested = set(terms)
    # A complete catalog ID wins over token scoring.
    exact = [name for name, _ in candidates if tuple(words(name)) == terms]
    if len(exact) == 1:
        return exact[0]
    matches = [(name, tokens) for name, tokens in candidates if requested <= tokens]
    if not matches:
        fail("model phrase does not match the live catalog")
    smallest = min(len(tokens - requested - PROVIDER_WORDS) for _, tokens in matches)
    names = sorted(name for name, tokens in matches if len(tokens - requested - PROVIDER_WORDS) == smallest)
    if len(names) != 1:
        fail(f"model phrase is ambiguous: {', '.join(names)}")
    return names[0]


def parse_codex_phrase(phrase: str) -> ParsedPhrase:
    if phrase.strip().lower() == "default":
        phrase = "astra"
    parsed = parse_phrase(phrase, keep_effort=False, effort_aliases=CODEX_EFFORT_ALIASES)
    if set(parsed.terms) <= {"gpt", "codex", "6"} and "6" in parsed.terms:
        fail("model phrase is ambiguous: name astra, sol, or luna")
    return parsed


def codex_route(
    phrase: str,
    *,
    helper_model: bool = False,
    coordinator: bool = False,
    ignore_effort: bool = False,
    ignore_fast: bool = False,
) -> dict[str, object]:
    parsed = None if helper_model else parse_codex_phrase(phrase)
    try:
        models, hidden = model_catalog.codex_catalog(run_catalog(["codex", "debug", "models"]))
    except ValueError as error:
        fail(str(error))
    if helper_model and any(model["slug"] == phrase for model in models):
        # An ID suffix such as -max is part of the configured model name.
        model_id = phrase
        parsed = ParsedPhrase((), None, False)
    else:
        if helper_model:
            # Both launchers keep HELPER_MODEL verbatim when no route is available.
            looks_like_id = not re.search(r"\s", phrase) and re.search(r"[\d._:/-]", phrase)
            if phrase in hidden or looks_like_id:
                fail("configured model ID is not listed")
        parsed = parsed or parse_codex_phrase(phrase)
        model_id = choose(
            [
                (str(model["slug"]), candidate_tokens(str(model["slug"]), str(model.get("display_name", ""))))
                for model in models
            ],
            parsed.terms,
        )
    model = next(item for item in models if item["slug"] == model_id)
    efforts = {str(item.get("effort")) for item in model.get("supported_reasoning_levels", [])}
    requested_effort = None if ignore_effort else parsed.effort
    if requested_effort and requested_effort not in efforts:
        fail(f"{model_id} does not support effort {requested_effort}")
    service_tiers = model.get("service_tiers", [])
    fast_tier_ids = {
        str(item.get("id", "")).strip()
        for item in service_tiers
        if str(item.get("name", "")).lower() == "fast" and str(item.get("id", "")).strip()
    }
    fast_advertised = "fast" in model.get("additional_speed_tiers", []) or bool(fast_tier_ids)
    requested_fast = False if ignore_fast else parsed.fast
    if requested_fast and not fast_advertised:
        fail(f"{model_id} does not support fast service")
    if requested_fast and len(fast_tier_ids) != 1:
        fail(f"{model_id} does not publish one Fast service tier ID")
    service_tier = next(iter(fast_tier_ids)) if requested_fast else "default"
    effort = requested_effort or model.get("default_reasoning_level")
    coordinator_effort = ""
    if (
        coordinator
        and requested_effort is not None
    ):
        coordinator_effort = requested_effort
    elif (
        coordinator
        and requested_effort is None
        and "astra" in candidate_tokens(model_id, str(model.get("display_name", "")))
        and "persistent" in efforts
    ):
        effort = "persistent"
        coordinator_effort = effort
    if effort and effort not in efforts:
        fail(f"{model_id} has an invalid default effort")
    argv = ["-m", model_id]
    if effort:
        argv.extend(["-c", f'model_reasoning_effort="{effort}"'])
    # Override a user or profile Fast setting on normal routes too.
    argv.extend(["-c", f'service_tier="{service_tier}"'])
    return {
        "kind": "codex",
        "model": model_id,
        "effort": effort,
        "coordinator_effort": coordinator_effort,
        "fast": requested_fast,
        "service_tier": service_tier,
        "argv": argv,
    }


def claude_route(phrase: str) -> dict[str, object]:
    if phrase.strip().lower() == "default":
        phrase = "opus high"
    parsed = parse_phrase(phrase, keep_effort=False)
    try:
        catalog = claude_model_catalog(run_catalog)
    except ValueError as error:
        fail(str(error))
    choice = choose([(name, candidate_tokens(name)) for name in sorted(catalog)], parsed.terms)
    model_id, efforts = catalog[choice]
    if parsed.fast:
        fail("Claude help does not publish a Fast route")
    if parsed.effort and parsed.effort not in efforts:
        fail(f"Claude does not support effort {parsed.effort}")
    argv = ["--model", model_id]
    if parsed.effort:
        argv.extend(["--effort", parsed.effort])
    return {"kind": "claude", "model": model_id, "effort": parsed.effort, "fast": False, "argv": argv}


def cursor_catalog() -> list[tuple[str, set[str]]]:
    rows: list[tuple[str, set[str]]] = []
    for line in run_catalog(["agent", "--list-models"]).splitlines():
        match = re.match(r"^(\S+)\s+-\s+(.+)$", line.strip())
        if match:
            rows.append((match.group(1), candidate_tokens(match.group(1), match.group(2))))
    return rows


def cursor_route(phrase: str) -> dict[str, object]:
    rows = cursor_catalog()
    if phrase.strip().lower() == "default":
        names = [name for name, _ in rows]
        for preferred in ("gpt-5.6-sol-high-fast",):
            if preferred in names:
                model_id = preferred
                break
        else:
            eligible = [
                name
                for name, tokens in rows
                if "high" in tokens
                and "fast" in tokens
                and "composer" not in tokens
                and "grok" not in tokens
                and name != "auto"
            ]
            if not eligible:
                fail("Cursor catalog has no high and fast default")
            model_id = eligible[0]
        return {"kind": "cursor", "model": model_id, "effort": "high", "fast": True, "argv": ["--model", model_id]}
    parsed = parse_phrase(phrase, keep_effort=True)
    model_id = choose(rows, parsed.terms)
    chosen = parse_phrase(model_id, keep_effort=True)
    return {"kind": "cursor", "model": model_id, "effort": chosen.effort or parsed.effort,
            "fast": chosen.fast or parsed.fast, "argv": ["--model", model_id]}


def grok_catalog() -> list[tuple[str, set[str]]]:
    rows: list[tuple[str, set[str]]] = []
    for line in run_catalog(["grok", "models"]).splitlines():
        match = re.match(r"^[*-]\s+(\S+)", line.strip())
        if match:
            rows.append((match.group(1), candidate_tokens(match.group(1))))
    return rows


def grok_route(phrase: str) -> dict[str, object]:
    rows = grok_catalog()
    if phrase.strip().lower() == "default":
        names = [name for name, _ in rows]
        preferred = (
            ("grok-4.7-build-fast", "medium"),
            ("grok-4.7", "high"),
            ("grok-4.7-high-fast", "high"),
            ("grok-4.7-fast", "high"),
            ("grok-4.6-high-fast", "high"),
            ("grok-4.6-fast", "high"),
            ("grok-4.6", "high"),
            ("grok-4.5-high-fast", "high"),
            ("grok-4.5-fast", "high"),
            ("grok-4.5", "high"),
        )
        choice = next(((name, effort) for name, effort in preferred if name in names), None)
        if choice is None:
            fail("Grok catalog has no approved default")
        model_id, effort = choice
        fast = "fast" in candidate_tokens(model_id)
        argv = ["-m", model_id, "--reasoning-effort", effort]
        return {"kind": "grok", "model": model_id, "effort": effort, "fast": fast, "argv": argv}
    parsed = parse_phrase(phrase, keep_effort=False)
    terms = (*parsed.terms, "fast") if parsed.fast else parsed.terms
    named = parse_phrase(phrase, keep_effort=True).terms
    exact = next((name for name, _ in rows if tuple(words(name)) == named), None)
    model_id = exact or choose(rows, terms)
    argv = ["-m", model_id]
    if parsed.effort:
        argv.extend(["--reasoning-effort", parsed.effort])
    return {"kind": "grok", "model": model_id, "effort": parsed.effort,
            "fast": "fast" in words(model_id), "argv": argv}


def fugu_catalog_path() -> str:
    home = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
    return os.path.join(home, "fugu.json")


def listed_fugu_models(text: str) -> list[dict[str, object]]:
    try:
        catalog = json.loads(text)
        rows = catalog["models"]
        if not isinstance(rows, list):
            raise ValueError("models is not a list")
        models = []
        for model in rows:
            if not isinstance(model, dict):
                raise ValueError("model is not an object")
            if model.get("visibility") != "list":
                continue
            slug = model.get("slug")
            levels = model.get("supported_reasoning_levels", [])
            if not isinstance(slug, str) or not slug:
                raise ValueError("model has no slug")
            if not isinstance(levels, list) or any(
                not isinstance(level, dict) or not isinstance(level.get("effort"), str)
                for level in levels
            ):
                raise ValueError("model has invalid effort levels")
            models.append(model)
        if not models:
            raise ValueError("models is empty")
        return models
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        raise ValueError(f"Fugu returned an unparseable catalog ({error})") from error


def read_fugu_catalog() -> list[dict[str, object]]:
    path = fugu_catalog_path()
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
    except OSError as error:
        fail(f"catalog unavailable: {path} ({error})")
    try:
        return listed_fugu_models(text)
    except ValueError as error:
        fail(str(error))


def fugu_effort(model: dict[str, object], requested: str | None) -> str:
    levels = model_catalog.fugu_efforts(model.get("supported_reasoning_levels", []))
    slug = str(model.get("slug"))
    if requested and requested not in levels:
        fail(f"{slug} does not support effort {requested}")
    if requested:
        return requested
    if "high" in levels:
        return "high"
    if not levels:
        fail(f"{slug} has no effort levels")
    return sorted(levels)[0]


def fugu_result(model: dict[str, object], effort: str) -> dict[str, object]:
    slug = str(model.get("slug"))
    return {
        "kind": "fugu",
        "model": slug,
        "effort": effort,
        "fast": False,
        "argv": ["-p", "fugu", "-m", slug, "-c", f'model_reasoning_effort="{effort}"'],
    }


def fugu_route(phrase: str) -> dict[str, object]:
    # The installed catalog can still list this retired slug. Do not route it.
    models = [model for model in read_fugu_catalog()
              if model.get("slug") not in model_catalog.RETIRED_FUGU]
    by_slug = {str(model.get("slug")): model for model in models}
    normalized = phrase.strip().lower()
    if normalized == "default":
        if "fugu" not in by_slug:
            fail("Fugu catalog has no regular fugu model")
        return fugu_result(by_slug["fugu"], fugu_effort(by_slug["fugu"], None))
    tokens = ["xhigh" if token == "deep" else token for token in words(phrase)]
    if "fast" in tokens:
        fail("Fugu does not publish a Fast route")
    name_max = "max" in tokens and "ultra" not in tokens and not any(
        token[:1].isdigit() or token.startswith("v") and any(char.isdigit() for char in token)
        for token in tokens
    )
    effort_words = {"high", "xhigh"} if name_max else {"high", "xhigh", "max"}
    efforts = [token for token in tokens if token in effort_words]
    if len(set(efforts)) > 1:
        fail("model phrase has more than one effort")
    effort = efforts[0] if efforts else None
    terms = tuple(token for token in tokens if token not in {*effort_words, "fast", *STOP_WORDS})
    if not terms:
        fail("model phrase does not name a model family")
    if terms == ("fugu",) and "fugu" not in by_slug:
        fail("Fugu catalog has no regular fugu model")
    ultra_preference = ("fugu-ultra-v2.0", "fugu-ultra", "fugu-ultra-v1.1")
    versioned = any(
        token[:1].isdigit() or (token.startswith("v") and any(char.isdigit() for char in token))
        for token in terms
    )
    if "ultra" in terms and not versioned:
        chosen = None
        if effort == "max":
            for slug in ultra_preference:
                row = by_slug.get(slug)
                levels = {
                    str(level.get("effort"))
                    for level in (row or {}).get("supported_reasoning_levels", [])
                    if isinstance(level, dict)
                }
                if "max" in levels:
                    chosen = slug
                    break
        if chosen is None:
            chosen = next((slug for slug in ultra_preference if slug in by_slug), None)
        if chosen is None:
            fail("Fugu catalog has no Ultra model")
        return fugu_result(by_slug[chosen], fugu_effort(by_slug[chosen], effort))
    model_id = choose(
        [
            (
                str(model.get("slug", "")),
                candidate_tokens(str(model.get("slug", "")), str(model.get("display_name", ""))),
            )
            for model in models
        ],
        terms,
    )
    model = by_slug[model_id]
    return fugu_result(model, fugu_effort(model, effort))


def gemini_route(phrase: str) -> dict[str, object]:
    try:
        if phrase == "list":
            return model_catalog.gemini_inventory()
        return model_catalog.gemini_route_info(phrase)
    except (ValueError, OSError) as error:
        fail(str(error))


def main() -> int:
    flags = set(sys.argv[1:])
    arguments = [
        argument
        for argument in sys.argv[1:]
        if argument not in {"--helper-model", "--coordinator", "--ignore-effort", "--ignore-fast"}
    ]
    coordinator = "--coordinator" in flags
    ignore_effort = "--ignore-effort" in flags
    ignore_fast = "--ignore-fast" in flags
    if len(arguments) < 2 or arguments[0] not in {
        "codex", "claude", "cursor", "grok", "fugu", "gemini"
    }:
        print("usage: model-route <codex|claude|cursor|grok|fugu|gemini> <spoken model phrase|default>", file=sys.stderr)
        return 2
    phrase = " ".join(arguments[1:]).strip()
    try:
        routes = {
            "claude": claude_route,
            "codex": codex_route,
            "cursor": cursor_route,
            "grok": grok_route,
            "fugu": fugu_route,
            "gemini": gemini_route,
        }
        if coordinator and arguments[0] != "codex":
            raise RouteError("--coordinator is only supported for Codex")
        if arguments[0] == "codex":
            route = routes[arguments[0]](
                phrase,
                helper_model="--helper-model" in flags,
                coordinator=coordinator,
                ignore_effort=ignore_effort,
                ignore_fast=ignore_fast,
            )
            if "--helper-model" in flags:
                route["exact_model"] = route["model"] == phrase
        else:
            route = routes[arguments[0]](phrase)
    except RouteError as error:
        print(f"model-route: {error}", file=sys.stderr)
        return 2
    print(json.dumps(route, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
