"""Enable and manage Copy terminal ID on Herdr desktop tabs."""
from __future__ import annotations

from itertools import count
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Callable

import field_status as field

SHIPPED_LAYOUTS = {"main", "terminals", "win98"}
SHIPPED_MODS = {
    "agents", "changes", "confirm", "files", "help", "machine-add", "menu",
    "new-menu", "pane", "peek", "picker", "prompt", "sheet-pane", "sheet-side",
    "sheet-tabs", "spaces", "tabs", "terminals-bar", "terminals-pane", "toast",
    "win98", "workspace-chrome", "workspace-status", "worktree",
}

TAB_ADDRESS_FN = """function tabAddress(tabId) {
  const own = panes().filter(p => p.tab === tabId && p.terminal);
  return (own.find(p => p.focused) ?? own[0])?.terminal ?? null;
}"""

HERDR_IMPORT_RE = re.compile(r"""\bimport\s*\{([^}]+)\}\s*from\s*["']herdr["'](?:[ \t]*;)?""")
TAB_OVERLAY_RE = re.compile(
    r"""\bopenOverlay\(\s*\{\s*mod:\s*(?P<mod>[^,{}]+?)\s*,"""
    r"""[^{}]*?\bprops:\s*\{\s*tab:\s*["']tab["']""",
)


class TabCopyUnsupported(RuntimeError):
    """The active layout or its tab/menu mods do not match a supported tab bar."""


def app_home() -> Path:
    configured = os.environ.get("HERDR_APP_HOME", "").strip()
    return Path(configured).expanduser() if configured else Path.home() / ".config/herdr-app"


def write_text_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def shipped_inventory(home: Path) -> tuple[set[str], set[str]]:
    layouts = set(SHIPPED_LAYOUTS)
    mods = set(SHIPPED_MODS)
    installed = field.read_json(home / "installed.json", {})
    if isinstance(installed, dict):
        for key in installed:
            if not isinstance(key, str):
                continue
            if key.startswith("layout:"):
                layouts.add(key.split(":", 1)[1])
            else:
                mods.add(key)
    return layouts, mods


def copy_names(base: str, source: str):
    yield base
    yield f"{source}-lantern"
    for index in count(2):
        yield f"{base}-{index}"


def check_name(name: str) -> str:
    # A layout or mod name is a single file name in the desktop app's home.
    if not isinstance(name, str) or not name or name in (".", "..") or "/" in name or "\\" in name or Path(name).drive:
        raise TabCopyUnsupported("Invalid desktop layout or mod name")
    return name


def free_layout_name(home: Path, source: str, shipped_layouts: set[str]) -> str:
    settings = field.read_json(home / "settings.json", {})
    saved = settings.get("layouts") if isinstance(settings, dict) else {}
    saved_names = set(saved) if isinstance(saved, dict) else set()
    for candidate in copy_names(f"my-{source}", source):
        if (candidate not in shipped_layouts and candidate not in saved_names
                and not os.path.lexists(home / "layouts" / f"{candidate}.json")
                and not os.path.lexists(home / "layouts" / ".state" / f"{candidate}.json")):
            return candidate


def free_mod_name(home: Path, source: str, role: str, shipped_mods: set[str]) -> str:
    if role == "menu":
        base = "my-menu" if source == "menu" else f"my-{source}"
    else:
        base = "my-tabs" if source in {"sheet-tabs", "tabs"} else f"my-{source}"
    for candidate in copy_names(base, source):
        if candidate not in shipped_mods and not os.path.lexists(home / "mods" / candidate):
            return candidate


def find_tabs_block(node: object) -> dict | None:
    if not isinstance(node, dict):
        return None
    content = node.get("content")
    if (node.get("id") == "tabs" and node.get("type") == "block"
            and isinstance(content, dict) and isinstance(content.get("mod"), str)):
        return node
    for child in node.get("children") or ():
        found = find_tabs_block(child)
        if found is not None:
            return found
    return None


# Restrict edits to the menu and event-handler shapes Herdr ships. Ignore
# delimiters in comments and string contents, preserving source offsets.
_LITERALS = re.compile(r"""//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`""", re.S)


def _structure(js: str) -> str:
    # Keep only the two literal selectors. Other strings occupy their original
    # spans so a verified mod name can be read or replaced in the source.
    def mask(match):
        token = match[0]
        if token.startswith("/"):
            return " " * len(token)
        if token[1:-1] in ("tab", "herdr"):
            return token
        return token[0] + "~" * (len(token) - 2) + token[-1]

    return _LITERALS.sub(mask, js)


def _tab_popup(js: str) -> re.Match[str]:
    matches = list(TAB_OVERLAY_RE.finditer(_structure(js)))
    if not matches:
        raise TabCopyUnsupported("Tab bar mod has no tab context-menu popup")
    if len(matches) != 1 or not re.fullmatch(r"""["'][^"']+["']""", matches[0]["mod"]):
        raise TabCopyUnsupported("Ambiguous tab context-menu popup")
    return matches[0]


def find_tab_menu_mod(tab_js: str) -> str:
    start, end = _tab_popup(tab_js).span("mod")
    return tab_js[start + 1:end - 1]


def rewrite_tab_menu_overlay(tab_js: str, menu_mod: str) -> str:
    popup = _tab_popup(tab_js)
    start, end = popup.span("mod")
    width = re.compile(r"\bwidth:\s*(\d+)\b").search(popup.string, end, popup.end())
    if width and int(width[1]) < 230:
        tab_js = tab_js[:width.start(1)] + "230" + tab_js[width.end(1):]
    return tab_js[:start] + json.dumps(menu_mod, ensure_ascii=False) + tab_js[end:]


def _herdr_import(js: str) -> tuple[re.Match[str], dict[str, str]]:
    matches = list(HERDR_IMPORT_RE.finditer(_structure(js)))
    if len(matches) != 1:
        raise TabCopyUnsupported('Expected one named import from "herdr"')
    match = matches[0]
    exported_to_local = {}
    for item in match[1].split(","):
        if not item.strip():
            continue
        parts = re.split(r"\s+as\s+", item.strip(), maxsplit=1)
        if parts[0] in ("panes", "notify") and parts[0] != parts[-1]:
            raise TabCopyUnsupported(f"Cannot patch aliased Herdr import: {parts[0]}")
        exported_to_local[parts[0]] = parts[-1]
    return match, exported_to_local


def _with_tab_address(js: str) -> tuple[str, str]:
    match, imports = _herdr_import(js)
    code = _code(js)
    if re.search(r"\btabAddress\b", code):
        if not _known_tab_helper(code):
            raise TabCopyUnsupported("Conflicting tabAddress binding")
    else:
        js = js[:match.end()] + "\n\n" + TAB_ADDRESS_FN + js[match.end():]
    missing = [name for name in ("panes", "notify", "window") if name not in imports]
    if missing:
        pos = match.start(1)
        js = js[:pos] + " " + ", ".join(missing) + "," + js[pos:]
    return js, imports.get("window", "window")


def _code(js: str) -> str:
    def mask(match):
        token = match.group()
        if token[1:-1] in ("tab", "left", "copy", "Copy terminal ID", "choose", "tab.select"):
            return token
        return " " * len(token)

    return _LITERALS.sub(mask, js)


def _end(code: str, start: int) -> int:
    opening = code[start]
    closing = {"{": "}", "[": "]", "(": ")"}[opening]
    depth = 0
    for i in range(start, len(code)):
        if code[i] == opening:
            depth += 1
        elif code[i] == closing:
            depth -= 1
            if not depth:
                return i
    raise TabCopyUnsupported("Unrecognized Desktop mod block")


_ITEMS_SWITCH = re.compile(
    r"\bfunction\s+items\s*\(\s*p\s*(?:,\s*git\s*)?\)\s*\{\s*"
    r"(?:p\s*=\s*p\s*\?\?\s*\{\s*\}\s*;\s*)?"
    r"const\s+tg\s*=\s*p\??\.target\s*(?:\?\?\s*\{\s*\}\s*)?;\s*"
    r"switch\s*\(\s*p\??\.tab\s*\)\s*\{")


def _tab_menu(code: str) -> tuple[int, int, int]:
    cases = list(re.finditer(r"""\bcase\s+["']tab["']\s*:\s*""", code))
    if len(cases) == 1:
        start = cases[0].end()
        switch = _ITEMS_SWITCH.search(code)
        if not switch:
            raise TabCopyUnsupported("Cannot verify the tab menu target")
        switch_end = _end(code, switch.end() - 1)
        if not switch.end() <= cases[0].start() < switch_end:
            raise TabCopyUnsupported("Cannot verify the tab menu target")
        # Only member reads are expected here. A local declaration could hide the target.
        if re.search(r"\btg\b(?!\s*\??\.)", code[switch.end():switch_end]):
            raise TabCopyUnsupported("Ambiguous tab menu target")
        if code.startswith("{", start):
            stop = _end(code, start)
            for m in re.finditer(r"\breturn[ \t]*\[", code[start:stop]):
                # A return inside a guard or nested helper doesn't end the case.
                array = start + m.end() - 1
                end = _end(code, array)
                if (end < stop and code[end + 1:stop].strip() in ("", ";")
                        and code[start:start + m.start()].rstrip().endswith(("{", ";", "}"))):
                    return start, array, end
        elif match := re.match(r"return[ \t]*\[", code[start:]):
            array = start + match.end() - 1
            return start, array, _end(code, array)
    raise TabCopyUnsupported('Menu mod has an unrecognized `case "tab"` block')


def _body(code: str, pattern: str) -> str:
    match = re.search(pattern + r"\s*\{", code)
    return code[match.end():_end(code, match.end() - 1)] if match else ""


def _known_tab_helper(code: str) -> bool:
    return ("".join(TAB_ADDRESS_FN.split()) in "".join(code.split())
            and len(re.findall(r"\bfunction\s+tabAddress\b", code)) == 1
            and not re.search(r"\btabAddress\b(?!\s*\()", code))


def _terminal_lookup(code: str, target: str, script: str, use: str) -> bool:
    # Keep the immutable lookup and its use adjacent. A second scope or a
    # mutation between them could substitute a different tab's terminal.
    tab = re.escape(target)
    if _known_tab_helper(script) and re.search(rf"\bconst\s+address\s*=\s*tabAddress\({tab}\)\s*;\s*" + use, code):
        return True
    lookup = (r"\bconst\s+(?P<own>\w+)\s*=\s*panes\(\)\.filter\(\s*\(?(?P<pane>\w+)\)?\s*=>\s*"
              rf"(?P=pane)\.tab\s*===\s*{tab}\s*&&\s*(?P=pane)\.terminal\s*\)\s*;\s*"
              r"const\s+address\s*=\s*\((?P=own)\.find\(\(?(?P<p>\w+)\)?\s*=>\s*(?P=p)\.focused\)\s*"
              r"\?\?\s*(?P=own)\[0\]\)\?\.terminal(?:\s*\?\?\s*null)?\s*;\s*")
    match = re.search(lookup + use, code)
    return bool(match and match["pane"] != target.split(".")[0])


_BOUND_CHOOSE = re.compile(r"\bchoose\s*\(\s*it\s*,\s*cx\s*\)\s*\{")
_INDEX_CHOOSE = re.compile(
    r"\bchoose\s*\(\s*(i|itemOrIndex)\s*,\s*cx\s*\)\s*\{\s*const\s+it\s*=\s*"
    r"(?P<tuple_or_index>Array\.isArray\(\s*\1\s*\)\s*\?\s*\1\s*:\s*)?"
    r"items\(\s*props\(\)\s*,\s*this\.git\s*\)\s*\[\s*\1\s*\]\s*;")
_CLOSE_OVERLAY = r"closeOverlay\(\s*props\(\)\??\.overlay\s*\)\s*;"
_COPY_COMMAND = re.compile(r"""["'`]copy["'`]""")
_COPY_HINT = re.compile(r"""\bfunction\s+shortcut\s*\(\s*name\s*,\s*args\s*\)\s*\{\s*"""
                        r"""if\s*\(\s*name\s*===\s*["']copy["']\s*\)""")
_COPY_WRITE = re.compile(
    r"\s*(?:cx\.write_to_clipboard\(\s*it\[2\]\.address\s*\)"
    r"|const\s+(?:\{\s*address\s*\}\s*=\s*it\[2\]|address\s*=\s*it\[2\]\.address)\s*;"
    r"\s*cx\.write_to_clipboard\(\s*address\s*\))\s*;?")


def _has_menu_copy(js: str) -> bool:
    code = _code(js)
    try:
        if "panes" not in _herdr_import(js)[1]:
            return False
        start, array, end = _tab_menu(code)
        choose = _BOUND_CHOOSE.search(code) or _INDEX_CHOOSE.search(code)
        if not choose:
            return False
        # No intervening scope or reassignment may replace the selected tuple.
        action = _body(code[choose.end():], r"^\s*(?:if\s*\(\s*!it\s*\)\s*return\s*;\s*)?"
                       + _CLOSE_OVERLAY + r"""\s*if\s*\(\s*it\[1\]\s*===\s*["']copy["']\s*\)""")
    except TabCopyUnsupported:
        return False
    # The command belongs only to this row, its handler and an optional shortcut hint.
    row = (r"return\s*(?:\[\s*\.\.\.\s*\(\s*)?address\s*\?\s*\[\s*"
           r"""\[\s*["']Copy terminal ID["']\s*,\s*["']copy["']\s*,\s*\{\s*address\s*\}""")
    return bool(len(_COPY_COMMAND.findall(_COPY_HINT.sub("", code))) == 2
                and "Copy terminal ID" in code[array:end]
                and _terminal_lookup(code[start:end], "tg.id", code, row)
                and _COPY_WRITE.match(action) and action.count("write_to_clipboard") == 1)


_CHOOSE_CALL = re.compile(r"(?<![.\w$])this\s*\.\s*choose\s*\(")
_BOUND_ARGS = re.compile(r"\s*(it|list\s*\[\s*this\.at\s*\])\s*,\s*cx\s*\)")
_RENDER_LIST = re.compile(r"\bconst\s+list\s*=\s*items\(\s*props\(\)\s*,\s*this\.git\s*\)\s*;")
_ITEM_MAP = re.compile(r"(?<![.\w$])list\s*\.map\s*\(\s*\(\s*it\s*,\s*i\s*\)\s*=>")


def _callback_end(code: str, start: int, stop: int) -> int:
    # The optional second argument to map is outside the callback's scope.
    i = start
    while i < stop:
        if code[i] in ",)":
            return i
        if code[i] in "([{":
            i = _end(code, i)
        i += 1
    raise TabCopyUnsupported("Unrecognized menu item callback")


def _bound_choices(js: str) -> bool:
    code = _code(js)
    calls = list(_CHOOSE_CALL.finditer(code))
    # Changing the signature is safe only when every reference is accounted for.
    if not _BOUND_CHOOSE.search(code) or len(re.findall(r"\bchoose\b", code)) != 1 + len(calls):
        return False
    if re.search(r"\bthis\s*(?:\?\.\s*)?\[", code):
        return False
    if any(m[0].startswith("`") and "choose" in m[0] for m in _LITERALS.finditer(js)):
        return False
    # A personal mod may delegate the click or key to another method.
    # Neither render's list nor the map callback's item is in scope there.
    render = re.search(r"\brender\s*\([^)]*\)\s*\{", code)
    if not calls:
        return render is None
    if not render:
        return False
    try:
        end = _end(code, render.end() - 1)
        items = _RENDER_LIST.search(code, render.end(), end)
        if not items or "{" in code[render.end():items.start()]:
            return False
        maps = list(_ITEM_MAP.finditer(code, items.end(), end))
        if len(maps) != 1:
            return False
        start = maps[0].end()
        stop = _callback_end(code, start, end)
        # Reject nested parameters and declarations. The shipped render reads
        # item/list members and uses the index for comparisons and offsets.
        body = _ITEM_MAP.sub("", code[items.end():end])
        body = re.sub(r"\bthis\s*\.\s*choose\s*\(\s*it\s*,\s*cx\s*\)", "", body)
        if re.search(r"\b(?:it|list)\b(?!\s*[.\[])", body):
            return False
        if re.search(r"\bi\b(?!\s*(?:[<>]|===|!==|[+-]\s*\d))", body):
            return False
    except TabCopyUnsupported:
        return False
    for call in calls:
        args = _BOUND_ARGS.match(code, call.end())
        if not args or not items.end() <= call.start() < end:
            return False
        if args[1] == "it" and not start <= call.start() < stop:
            return False
    return True


def is_menu_mod_patched(menu_js: str) -> bool:
    return _has_menu_copy(menu_js) and _bound_choices(menu_js)


def _copies_terminal(gesture: str, target: str, script: str) -> bool:
    write = (r"(?:if\s*\(\s*address\s*\)\s*\{?\s*|if\s*\(\s*!address\s*\)\s*return\s*;\s*)"
             r"cx\.write_to_clipboard\(\s*address\s*\)")
    return gesture.count("write_to_clipboard") == 1 and _terminal_lookup(gesture, target, script, write)


def _selection_guarded(code: str, end: int, tracks_press: bool) -> bool:
    if "tab.select" not in code:
        return True
    if not tracks_press:
        return False
    # Only the paired release handler may select this tab.
    following = code[end + 1:]
    release = re.match(r"""\s*\)\s*\.on_(mouse_up\(\s*["']left["']\s*,|click\()\s*\([^)]*\)\s*=>\s*\{""",
                       following)
    if not release:
        return False
    stop = _end(following, release.end() - 1)
    body = "".join(following[release.end():stop].split()).replace("'", '"')
    if "tab.select" in following[stop:] or body.count("tab.select") != 1:
        return False
    if release[1].startswith("click"):
        return body.startswith('if(!this.copyPress)run("tab.select",')
    return body.startswith(("if(this.copyPress)return;",
                            "if(this.copyPress){this.copyPress=false;cx.stop_propagation();return;}"))


def is_tab_copy_gesture_present(tab_js: str) -> bool:
    code = _code(tab_js)
    left = r"""\.on_mouse_down\(\s*["']left["']\s*,\s*\(\s*e\s*,\s*cx\s*\)\s*=>\s*\{"""
    modifier = r"e\.modifiers\??\.platform"
    try:
        if "panes" not in _herdr_import(tab_js)[1]:
            return False
        for m in re.finditer(left, code):
            end = _end(code, m.end() - 1)
            handler = code[m.end():end]
            tracks_press = bool(re.search(rf"this\.copyPress\s*=[^;]*{modifier}[^;]*;", handler))
            if "tab.select" in handler or not _selection_guarded(code, end, tracks_press):
                continue
            condition = r"this\.copyPress" if tracks_press else modifier
            gesture = _body(handler, rf"if\s*\(\s*{condition}\s*\)")
            if _copies_terminal(gesture, "c.id", code):
                return True
            if re.search(r"copyAddress\(\s*c\.id\s*,\s*cx\s*\)", gesture):
                helper = _body(code, r"function\s+copyAddress\(\s*tabId\s*,\s*cx\s*\)")
                if _copies_terminal(helper, "tabId", code):
                    return True
    except TabCopyUnsupported:
        return False
    return False


def is_tab_mod_patched(tab_js: str, menu_mod: str) -> bool:
    if not is_tab_copy_gesture_present(tab_js):
        return False
    try:
        return find_tab_menu_mod(tab_js) == menu_mod
    except TabCopyUnsupported:
        return False


def patch_menu_js(source: str) -> str:
    source = source.replace("\r\n", "\n")
    if _has_menu_copy(source):
        return _bind_menu_choice(source)
    if _COPY_COMMAND.search(_code(source)):
        raise TabCopyUnsupported("Cannot verify the existing copy command and focused terminal lookup")
    js, win_fn = _with_tab_address(source)
    code = _code(js)
    start, array, end = _tab_menu(code)
    if "Copy terminal ID" in code[start:end]:
        raise TabCopyUnsupported("Unrecognized existing terminal copy action")
    # Keep the new binding local to the item, even if the case uses "address".
    js = js[:array + 1] + """
        ...(() => {
          const address = tabAddress(tg.id);
          return address ? [["Copy terminal ID", "copy", { address }]] : [];
        })(),""" + js[array + 1:]

    shortcut_re = re.compile(r"(function\s+shortcut\s*\(\s*name\s*,\s*args\s*\)\s*\{)")
    js, count = shortcut_re.subn(
        rf'\1\n  if (name === "copy") return {win_fn}()?.platform === "macos" ? "⌘-click" : "";',
        js,
        count=1,
    )
    if count != 1:
        raise TabCopyUnsupported("Menu mod has an unrecognized `shortcut` function")

    js = _bind_menu_choice(js)
    close_re = re.compile(_CLOSE_OVERLAY)
    copy_branch = (
        '\n    if (it[1] === "copy") {\n'
        "      const { address } = it[2];\n"
        "      cx.write_to_clipboard(address);\n"
        "      notify({ title: `Copied ${address}` });\n"
        "      return;\n"
        "    }"
    )
    code = _code(js)
    choose = _BOUND_CHOOSE.search(code)
    if not choose:
        raise TabCopyUnsupported("Menu mod has an unrecognized `choose` handler")
    close_match = close_re.search(code, choose.end(), _end(code, choose.end() - 1))
    if not close_match:
        raise TabCopyUnsupported("Menu mod `choose` handler has no `closeOverlay` call")
    js = js[:close_match.end()] + copy_branch + js[close_match.end():]

    if not is_menu_mod_patched(js):
        raise TabCopyUnsupported("Patched menu mod failed self-verification")
    return js


def _bind_menu_choice(js: str) -> str:
    # An optional first row can disappear between rendering and selection.
    # Recomputing by index could turn New tab into Close.
    code = _code(js)
    if _bound_choices(js):
        return js
    # Previous Lantern clones accepted either a tuple or an index. Their
    # callers could still pass an index when formatting differed.
    choose = _INDEX_CHOOSE.search(code)
    edits = []
    if choose:
        end = _end(code, code.index("{", choose.start()))
        # The removed index may still be used, including in a template interpolation.
        if re.search(rf"\b{choose[1]}\b", js[choose.end():end]):
            raise TabCopyUnsupported("Menu selection handler still uses the item index")
        edits.append((choose.start(), choose.end(), "choose(it, cx) {"))
    elif not _BOUND_CHOOSE.search(code):
        raise TabCopyUnsupported("Unrecognized menu selection handler")
    for call in _CHOOSE_CALL.finditer(code):
        if _BOUND_ARGS.match(code, call.end()):
            continue
        args = re.match(r"\s*(this\.at|i)\s*,\s*cx\s*\)", code[call.end():])
        if not args:
            raise TabCopyUnsupported("Unrecognized menu selection handler")
        replacement = "list[this.at]" if args[1] == "this.at" else "it"
        edits.append((call.end() + args.start(1), call.end() + args.end(1), replacement))
    for start, end, replacement in sorted(edits, reverse=True):
        js = js[:start] + replacement + js[end:]
    if not _bound_choices(js):
        raise TabCopyUnsupported("Unrecognized menu selection handler")
    return js


def patch_tab_js(source: str, menu_mod: str) -> str:
    source = source.replace("\r\n", "\n")
    js = rewrite_tab_menu_overlay(source, menu_mod)
    if is_tab_mod_patched(js, menu_mod):
        return js
    code = _code(js)
    if "write_to_clipboard" in code and re.search(r"e\.modifiers\??\.platform", code):
        raise TabCopyUnsupported("Cannot verify that Command-click copies the focused terminal without selecting the tab")

    js, win_fn = _with_tab_address(js)
    js = re.sub(
        r"(this\.pressed\s*=\s*null\s*;)(?!\s*this\.copyPress)",
        r"\1 this.copyPress = false;",
        js,
        count=1,
    )

    drag_tabs_re = re.compile(
        r'\.on_mouse_down\(\s*"left"\s*,\s*\(\s*e\s*,\s*cx\s*\)\s*=>\s*\{\s*'
        r'cx\.stop_propagation\(\)\s*;\s*'
        r'this\.pressed\s*=\s*([^;]+);\s*'
        r'if\s*\(\s*e\.click_count\s*===\s*2\s*\)\s*run\(\s*"tab\.rename"\s*,\s*\{\s*id:\s*c\.id\s*\}\s*\)\s*;\s*'
        r'\}\s*\)\s*'
        r'\.on_mouse_up\(\s*"left"\s*,\s*\(\s*\)\s*=>\s*\{',
    )
    terminals_bar_re = re.compile(
        r'(const\s+tab\s*=\s*\(\s*c\s*\)\s*=>\s*\{[\s\S]*?)return\s+own\(\s*h_flex\(\)\s*\)'
        r'([\s\S]*?)\.on_click\(\s*\(\s*\)\s*=>\s*run\(\s*"tab\.select"\s*,\s*\{\s*id:\s*c\.id\s*\}\s*\)\s*\)'
        r'(\s*\.on_mouse_down\(\s*"right"\s*,\s*)\(\s*\)\s*=>\s*(\n?\s*openOverlay\()',
    )

    if drag_tabs_re.search(js):
        def replace_drag(match: re.Match[str]) -> str:
            pressed_expr = match.group(1).strip()
            return (
                '.on_mouse_down("left", (e, cx) => {\n'
                "          cx.stop_propagation();\n"
                f'          this.copyPress = {win_fn}()?.platform === "macos" && Boolean(e.modifiers?.platform);\n'
                "          if (this.copyPress) {\n"
                "            this.pressed = null;\n"
                "            const address = tabAddress(c.id);\n"
                "            if (address) {\n"
                "              cx.write_to_clipboard(address);\n"
                "              notify({ title: `Copied ${address}` });\n"
                "            }\n"
                "            return;\n"
                "          }\n"
                f"          this.pressed = {pressed_expr};\n"
                '          if (e.click_count === 2) run("tab.rename", { id: c.id });\n'
                "        })\n"
                '        .on_mouse_up("left", (_e, cx) => {\n'
                "          if (this.copyPress) {\n"
                "            this.copyPress = false;\n"
                "            cx.stop_propagation();\n"
                "            return;\n"
                "          }"
            )

        js = drag_tabs_re.sub(replace_drag, js, count=1)
        js = re.sub(
            r'\.on_window_mouse_move\(\s*e\s*=>\s*\{\s*if\s*\(\s*e\.pressed_button\s*!==\s*"left"\s*\)\s*this\.pressed\s*=\s*null\s*;\s*\}\s*\)',
            '.on_window_mouse_move(e => { if (e.pressed_button !== "left") { this.pressed = null; this.copyPress = false; } })',
            js,
            count=1,
        )
        js = re.sub(
            r'\.on_mouse_up\(\s*"left"\s*,\s*\(\s*\)\s*=>\s*\{\s*this\.pressed\s*=\s*null\s*;\s*\}\s*\)',
            '.on_mouse_up("left", () => { this.pressed = null; this.copyPress = false; })',
            js,
            count=1,
        )
    elif terminals_bar_re.search(js):
        def replace_terminals_bar(match: re.Match[str]) -> str:
            return (
                f"{match.group(1)}return h_flex()"
                f"{match.group(2)}"
                '.on_mouse_down("left", (e, cx) => {\n'
                "          cx.stop_propagation();\n"
                f'          this.copyPress = {win_fn}()?.platform === "macos" && Boolean(e.modifiers?.platform);\n'
                "          if (this.copyPress) {\n"
                "            const address = tabAddress(c.id);\n"
                "            if (address) {\n"
                "              cx.write_to_clipboard(address);\n"
                "              notify({ title: `Copied ${address}` });\n"
                "            }\n"
                "          }\n"
                "        })\n"
                "        .on_click(() => {\n"
                '          if (!this.copyPress) run("tab.select", { id: c.id });\n'
                "          this.copyPress = false;\n"
                "        })"
                f'{match.group(3)}(_e, cx) => cx.stop_propagation() || {match.group(4).lstrip()}'
            )

        js = terminals_bar_re.sub(replace_terminals_bar, js, count=1)
    else:
        raise TabCopyUnsupported("Unrecognized tab bar click handler")

    if not is_tab_mod_patched(js, menu_mod):
        raise TabCopyUnsupported("Patched tab bar mod failed self-verification")
    return js


def read_app_status(run_fn: Callable[[list[str]], str], app_bin: str) -> dict | None:
    raw = run_fn([app_bin, "status"])
    if not raw or not raw.strip():
        return None
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("layout"), str) or not data["layout"]:
        return None
    return data


def inspect_layout(home: Path, layout_name: str) -> tuple[dict, str, str]:
    layout_path = home / "layouts" / f"{check_name(layout_name)}.json"
    if not layout_path.is_file():
        raise TabCopyUnsupported(f"Layout file not found: {layout_path}")
    tree = json.loads(layout_path.read_text(encoding="utf-8"))
    tabs_block = find_tabs_block(tree)
    if tabs_block is None:
        raise TabCopyUnsupported(f"Layout '{layout_name}' has no tabs block")
    tab_mod = check_name(tabs_block["content"]["mod"])
    tab_path = home / "mods" / tab_mod / "main.js"
    if not tab_path.is_file():
        raise TabCopyUnsupported(f"Tab mod file not found: {tab_path}")
    tab_js = tab_path.read_text(encoding="utf-8")
    return tree, tab_mod, tab_js


def _menu_source(home: Path, menu_mod: str) -> str:
    menu_path = home / "mods" / menu_mod / "main.js"
    try:
        return menu_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise TabCopyUnsupported(f"Cannot read menu mod {menu_path}: {exc}") from exc


def recorded_original_layout(record: dict, tree: dict | None = None) -> str | None:
    saved = record.get("original_layout")
    if isinstance(saved, str) and saved:
        return saved
    cloned = (tree or {}).get("cloned_from")
    source = cloned.get("name") if isinstance(cloned, dict) else None
    return source if isinstance(source, str) and source else None


def _managed_layouts(record: dict) -> dict:
    # Older installations saved only the most recent clone at the top level.
    layouts = record.get("layouts", {})
    if not isinstance(layouts, dict):
        raise TabCopyUnsupported("Invalid saved tab-copy layouts")
    layouts = layouts.copy()
    name = record.get("active_layout")
    if isinstance(name, str) and name:
        layouts[name] = {key: record.get(key) for key in ("tab_mod", "menu_mod", "original_layout")}
    return layouts


def _original(record: dict, layout: str, tabs: str, menu: str, tree: dict | None = None) -> str | None:
    saved = _managed_layouts(record).get(layout)
    if saved is not None and (not isinstance(saved, dict)
                              or (saved.get("tab_mod"), saved.get("menu_mod")) != (tabs, menu)):
        return None
    return recorded_original_layout(saved or {}, tree)


def _installation(layout: str, tab_mod: str, tab_js: str, menu_mod: str, menu_js: str,
                  shipped_layouts: set[str], shipped_mods: set[str]) -> str:
    if (layout in shipped_layouts or tab_mod in shipped_mods or menu_mod in shipped_mods
            or not is_tab_mod_patched(tab_js, menu_mod)):
        return "absent"
    if not _has_menu_copy(menu_js):
        return "absent"
    return "enabled" if _bound_choices(menu_js) else "needs_update"


def _legacy_rollback_menu(home: Path, tab_js: str, shipped_mods: set[str]) -> str | None:
    # The old installer kept only its latest record. Its original popup and
    # script checks can recover a switch target, never permission to edit JS.
    if not all(marker in tab_js for marker in ("function tabAddress(", "modifiers", "platform", "write_to_clipboard")):
        return None
    popup = re.search(r'openOverlay\(\s*\{\s*mod:\s*"([^"]+)"[^{}]*?props:\s*\{\s*tab:\s*"tab"', tab_js)
    if not popup or popup[1] in shipped_mods:
        return None
    try:
        menu = check_name(popup[1])
        js = _menu_source(home, menu)
    except TabCopyUnsupported:
        return None
    if all(marker in js for marker in ("function tabAddress(", '"Copy terminal ID"', "write_to_clipboard")):
        return menu
    return None


def tab_copy_status(state: Path, run_fn: Callable[[list[str]], str], app_bin: str,
                    home: Path | None = None) -> dict:
    home = home or app_home()
    record = field.read_json(state / "tab-copy.json", {})
    status = read_app_status(run_fn, app_bin)
    if status is None:
        raise RuntimeError("Herdr desktop status did not report an active layout")
    active_layout = status["layout"]
    shipped_layouts, shipped_mods = shipped_inventory(home)
    result = {
        "enabled": False,
        "disabled": bool(record.get("disabled")),
        "active_layout": active_layout,
        "original_layout": None,
    }
    try:
        tree, tab_mod, tab_js = inspect_layout(home, active_layout)
    except TabCopyUnsupported as exc:
        return {**result, "reason": str(exc)}

    original = None
    try:
        menu_mod = check_name(find_tab_menu_mod(tab_js))
        # The layout and both mod names identify a managed copy even if its menu broke.
        original = _original(record, active_layout, tab_mod, menu_mod)
        menu_js = _menu_source(home, menu_mod)
    except TabCopyUnsupported as exc:
        result["reason"] = str(exc)
    else:
        installed = _installation(active_layout, tab_mod, tab_js, menu_mod, menu_js, shipped_layouts, shipped_mods)
        result.update(enabled=installed == "enabled", needs_update=installed == "needs_update",
                      tab_mod=tab_mod, menu_mod=menu_mod)
        if not original and installed != "absent":
            original = _original(record, active_layout, tab_mod, menu_mod, tree)
    if not original and active_layout not in shipped_layouts and tab_mod not in shipped_mods:
        legacy_menu = _legacy_rollback_menu(home, tab_js, shipped_mods)
        if legacy_menu:
            original = _original(record, active_layout, tab_mod, legacy_menu, tree)
    result["original_layout"] = original
    if isinstance(original, str) and original:
        result["revert_command"] = f"herdr-app do layout.switch --name {original}"
    return result


def enable_tab_copy(state: Path, run_fn: Callable[[list[str]], str],
                    app_fn: Callable[..., dict], app_bin: str,
                    home: Path | None = None, *, auto: bool = False) -> dict | None:
    home = home or app_home()
    if auto and not (home / "layouts").is_dir():
        return None
    record = field.read_json(state / "tab-copy.json", {})
    if auto and record.get("disabled"):
        return {"status": "disabled"}

    status = read_app_status(run_fn, app_bin)
    if status is None:
        if auto:
            return None
        raise RuntimeError("Herdr desktop status did not report an active layout")

    active_layout = status["layout"]
    before_errors = status.get("errors") or ()
    shipped_layouts, shipped_mods = shipped_inventory(home)
    tree, source_tab_mod, tab_js = inspect_layout(home, active_layout)
    source_menu_mod = check_name(find_tab_menu_mod(tab_js))
    menu_js = _menu_source(home, source_menu_mod)

    installed = _installation(active_layout, source_tab_mod, tab_js, source_menu_mod, menu_js,
                              shipped_layouts, shipped_mods)
    if installed == "enabled":
        if record.get("disabled") and not auto:
            record["disabled"] = False
            field.write_json(state / "tab-copy.json", record)
        original = _original(record, active_layout, source_tab_mod, source_menu_mod, tree)
        result = {
            "status": "already_enabled",
            "active_layout": active_layout,
            "original_layout": original,
            "tab_mod": source_tab_mod,
            "menu_mod": source_menu_mod,
        }
        if isinstance(original, str) and original:
            result["revert_command"] = f"herdr-app do layout.switch --name {original}"
        return result

    original = _original(record, active_layout, source_tab_mod, source_menu_mod)
    choose = _INDEX_CHOOSE.search(_code(menu_js)) if installed == "needs_update" else None
    if not original and choose and choose[1] == "itemOrIndex" and choose["tuple_or_index"]:
        parent = _original(record, active_layout, source_tab_mod, source_menu_mod, tree)
        if parent:
            # Desktop duplicates share the parent's tab bar and its popup.
            # Lantern always cloned both mods when it created a layout.
            parent_tree = field.read_json(home / "layouts" / f"{check_name(parent)}.json", {})
            block = find_tabs_block(parent_tree)
            if not block or block["content"]["mod"] != source_tab_mod:
                original = parent
    original = check_name(original or active_layout)
    planned_menu = free_mod_name(home, source_menu_mod, "menu", shipped_mods)
    planned_tab = free_mod_name(home, source_tab_mod, "tabs", shipped_mods)
    target_layout = free_layout_name(home, active_layout, shipped_layouts)
    layout_path = home / "layouts" / f"{target_layout}.json"
    patch_menu_js(menu_js)
    patch_tab_js(tab_js, planned_menu)

    created_dirs: list[Path] = []
    layout_created = False
    clone_started = False

    def clone(kind: str, source: str, name: str, path: Path) -> None:
        if os.path.lexists(path):
            raise RuntimeError(f"Desktop {kind} already exists: {name}")
        reply = app_fn(f"{kind}.clone", **{"name": source, "as": name})
        # Only the requested, previously unused destination can belong to this attempt.
        if (not isinstance(reply, dict) or reply.get("ok") is False
                or any(reply.get(key, name) != name for key in ("name", kind))
                or path.is_symlink() or not path.exists()):
            raise RuntimeError(f"Herdr did not confirm the requested {kind} copy: {name}")

    def install_mod(source: str, name: str, patch: Callable[[str], str]) -> None:
        folder = home / "mods" / name
        clone("mod", source, name, folder)
        created_dirs.append(folder)
        script = folder / "main.js"
        write_text_atomic(script, patch(script.read_text(encoding="utf-8")))
        run_fn([app_bin, "check", str(folder)])

    def current() -> dict:
        view = read_app_status(run_fn, app_bin)
        if view is None:
            raise RuntimeError("Herdr did not report an active layout")
        return view

    try:
        install_mod(source_menu_mod, planned_menu, patch_menu_js)
        install_mod(source_tab_mod, planned_tab, lambda raw: patch_tab_js(raw, planned_menu))
        if current()["layout"] != active_layout:
            raise RuntimeError("The active layout changed during tab copy setup")

        # Herdr switches layouts as part of cloning, before we can edit the new file.
        clone_started = True
        clone("layout", active_layout, target_layout, layout_path)
        layout_created = True
        target_tree = json.loads(layout_path.read_text(encoding="utf-8"))
        block = find_tabs_block(target_tree)
        if block is None or block["content"]["mod"] != source_tab_mod:
            raise RuntimeError("The copied layout does not have the expected tab bar")
        block["content"]["mod"] = planned_tab
        write_text_atomic(layout_path, json.dumps(target_tree, indent=2) + "\n")
        after = current()
        if after["layout"] == active_layout:
            app_fn("layout.switch", name=target_layout)
            after = current()
        if after["layout"] != target_layout:
            raise RuntimeError("Herdr did not switch to the copied layout")
        errors = [str(err) for err in (after.get("errors") or ()) if err not in before_errors]
        if errors:
            raise RuntimeError("Herdr reported layout/mod errors: " + "; ".join(errors))
        saved = {
            "disabled": False,
            "original_layout": original,
            "active_layout": target_layout,
            "tab_mod": planned_tab,
            "menu_mod": planned_menu,
        }
        field.write_json(state / "tab-copy.json", {**saved, "layouts": _managed_layouts(record)})
    except BaseException:
        if clone_started:
            # Keep all files if the copy may still be active, even after a timeout.
            try:
                live = current()["layout"]
                if live == target_layout and layout_created:
                    app_fn("layout.switch", name=active_layout)
                    live = current()["layout"]
                if live != active_layout:
                    raise RuntimeError("The original layout is not active")
                if layout_created:
                    layout_path.unlink(missing_ok=True)
            except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                raise RuntimeError(f"Could not confirm rollback. Kept the desktop copies: {exc}") from exc
        for folder in reversed(created_dirs):
            shutil.rmtree(folder, ignore_errors=True)
        raise
    return {
        "status": "enabled",
        **saved,
        "revert_command": f"herdr-app do layout.switch --name {original}",
    }


def revert_tab_copy(state: Path, app_fn: Callable[..., dict],
                    layout_name: str | None = None,
                    run_fn: Callable[[list[str]], str] | None = None,
                    app_bin: str = "herdr-app",
                    home: Path | None = None) -> dict:
    record = field.read_json(state / "tab-copy.json", {})
    target = layout_name
    if target is None:
        if run_fn is None:
            target = recorded_original_layout(record)
        else:
            current = tab_copy_status(state, run_fn, app_bin, home)
            target = current["original_layout"]
            reverted = record.get("reverted_layout", record.get("original_layout"))
            if not target and current["disabled"] and current["active_layout"] == reverted:
                return {"status": "reverted", "active_layout": current["active_layout"], "disabled": True}
    if not target:
        raise RuntimeError("No matching active copy. Pass --layout <name> to select a layout")
    app_fn("layout.switch", name=check_name(target))
    if run_fn is not None:
        after = read_app_status(run_fn, app_bin)
        if not after or after["layout"] != target:
            raise RuntimeError("Herdr did not confirm the requested layout")
    record["disabled"] = True
    record["reverted_layout"] = target
    field.write_json(state / "tab-copy.json", record)
    return {"status": "reverted", "active_layout": target, "disabled": True}


def auto_enable_tab_copy(state: Path, run_fn: Callable[[list[str]], str],
                         app_fn: Callable[..., dict], app_bin: str,
                         home: Path | None = None) -> list[str]:
    home = home or app_home()
    try:
        enable_tab_copy(state, run_fn, app_fn, app_bin, home=home, auto=True)
        return []
    except TabCopyUnsupported as exc:
        if "has no tabs block" in str(exc):
            return []
        return [f"Tab terminal ID copy was skipped: {exc}"]
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        return [f"Tab terminal ID copy was not applied: {field.clean(exc, 240)}"]
