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

HERDR_IMPORT_RE = re.compile(r'import\s*\{([^}]+)\}\s*from\s*["\']herdr["\']\s*;?')
TAB_OVERLAY_RE = re.compile(
    r'(openOverlay\(\s*\{\s*mod:\s*)"([^"]+)"([^{}]*?props:\s*\{\s*tab:\s*"tab")',
    re.DOTALL,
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


def find_tab_menu_mod(tab_js: str) -> str:
    match = TAB_OVERLAY_RE.search(tab_js)
    if not match:
        raise TabCopyUnsupported("Tab bar mod has no tab context-menu popup")
    return match.group(2)


def rewrite_tab_menu_overlay(tab_js: str, menu_mod: str) -> str:
    def replace(match: re.Match[str]) -> str:
        tail = re.sub(
            r"\bwidth:\s*(\d+)\b",
            lambda m: f"width: {max(230, int(m.group(1)))}",
            match.group(3),
            count=1,
        )
        return f'{match.group(1)}"{menu_mod}"{tail}'

    updated, count = TAB_OVERLAY_RE.subn(replace, tab_js, count=1)
    if count != 1:
        raise TabCopyUnsupported("Tab bar mod has no tab context-menu popup")
    return updated


def ensure_herdr_imports(js: str, required: tuple[str, ...]) -> tuple[str, str]:
    match = HERDR_IMPORT_RE.search(js)
    if not match:
        raise TabCopyUnsupported('Missing import from "herdr"')
    raw_items = [item.strip() for item in match.group(1).split(",") if item.strip()]
    exported_to_local: dict[str, str] = {}
    for item in raw_items:
        parts = [part.strip() for part in item.split(" as ", 1)]
        exported_to_local[parts[0]] = parts[-1]
    for name in required:
        if name not in exported_to_local:
            raw_items.append(name)
            exported_to_local[name] = name
    win_fn = exported_to_local.get("window", "window")
    statement = f'import {{ {", ".join(raw_items)} }} from "herdr";'
    updated = js[:match.start()] + statement + js[match.end():]
    return updated, win_fn


def insert_tab_address(js: str) -> str:
    if "function tabAddress(" in js:
        return js
    match = HERDR_IMPORT_RE.search(js)
    if not match:
        raise TabCopyUnsupported('Missing import from "herdr"')
    insert_at = match.end()
    return js[:insert_at] + "\n\n" + TAB_ADDRESS_FN + js[insert_at:]


TAB_CASE_BLOCK_RE = re.compile(
    r'case\s+["\']tab["\']\s*:([\s\S]*?)(?=\n[ \t]*(?:case\s+|default\s*:)|\n[ \t]*\}\s*$)',
)
COPY_LABEL_RE = re.compile(r'["\']Copy terminal ID["\']')


def _tab_case_block(menu_js: str) -> str:
    match = TAB_CASE_BLOCK_RE.search(menu_js)
    return match.group(1) if match else ""


def is_menu_mod_patched(menu_js: str) -> bool:
    if "write_to_clipboard" not in menu_js:
        return False
    tab_case = _tab_case_block(menu_js)
    if not COPY_LABEL_RE.search(tab_case):
        return False
    return "function tabAddress(" in menu_js or ".terminal" in tab_case


def is_tab_copy_gesture_present(tab_js: str) -> bool:
    has_address = "function tabAddress(" in tab_js or ("panes(" in tab_js and ".terminal" in tab_js)
    return (
        has_address
        and "modifiers" in tab_js
        and "platform" in tab_js
        and "write_to_clipboard" in tab_js
    )


def is_tab_mod_patched(tab_js: str, menu_mod: str) -> bool:
    if not is_tab_copy_gesture_present(tab_js):
        return False
    try:
        return find_tab_menu_mod(tab_js) == menu_mod
    except TabCopyUnsupported:
        return False


def patch_menu_js(source: str) -> str:
    source = source.replace("\r\n", "\n")
    if is_menu_mod_patched(source):
        return source
    js, win_fn = ensure_herdr_imports(source, ("panes", "notify", "window"))
    js = insert_tab_address(js)

    tab_case_re = re.compile(
        r'(case\s+["\']tab["\']\s*:\s*)(\{\s*((?:(?!\bcase\s+|\bdefault\s*:)[\s\S])*?))?(return\s*\[\s*\n)([\s\S]*?\n[ \t]*\];)',
    )
    tab_match = tab_case_re.search(js)
    if not tab_match:
        raise TabCopyUnsupported('Menu mod has an unrecognized `case "tab"` block')
    already_braced = bool(tab_match.group(2))
    preamble = (tab_match.group(3) or "").strip()
    preamble_block = f"      {preamble}\n" if preamble else ""
    replacement = (
        'case "tab": {\n'
        + preamble_block
        + '      const address = tabAddress(tg.id);\n'
        + '      return [\n'
        + '        ...(address ? [["Copy terminal ID", "copy", { address }]] : []),\n'
        + tab_match.group(5)
        + ("" if already_braced else "\n    }")
    )
    js = js[:tab_match.start()] + replacement + js[tab_match.end():]

    shortcut_re = re.compile(r"(function\s+shortcut\s*\(\s*name\s*,\s*args\s*\)\s*\{)")
    if 'name === "copy"' not in js:
        js, count = shortcut_re.subn(
            rf'\1\n  if (name === "copy") return {win_fn}()?.platform === "macos" ? "⌘-click" : "";',
            js,
            count=1,
        )
        if count != 1:
            raise TabCopyUnsupported("Menu mod has an unrecognized `shortcut` function")

    choose_index_re = re.compile(
        r"choose\s*\(\s*i\s*,\s*cx\s*\)\s*\{\s*const\s+it\s*=\s*items\(\s*props\(\)\s*,\s*this\.git\s*\)\s*\[\s*i\s*\]\s*;",
    )
    if choose_index_re.search(js):
        js = choose_index_re.sub(
            "choose(itemOrIndex, cx) {\n    const it = Array.isArray(itemOrIndex) ? itemOrIndex : items(props(), this.git)[itemOrIndex];",
            js,
            count=1,
        )
        js = js.replace("this.choose(this.at, cx)", "this.choose(list[this.at], cx)")
        js = js.replace("this.choose(i, cx)", "this.choose(it, cx)")

    close_re = re.compile(r"(closeOverlay\(\s*props\(\)\??\.overlay\s*\)\s*;)")
    copy_branch = (
        '\n    if (it[1] === "copy") {\n'
        "      const { address } = it[2];\n"
        "      cx.write_to_clipboard(address);\n"
        "      notify({ title: `Copied ${address}` });\n"
        "      return;\n"
        "    }"
    )
    choose_pos = js.find("choose(")
    if choose_pos < 0:
        raise TabCopyUnsupported("Menu mod has no `choose` handler")
    close_match = close_re.search(js, choose_pos)
    if not close_match:
        raise TabCopyUnsupported("Menu mod `choose` handler has no `closeOverlay` call")
    js = js[:close_match.end()] + copy_branch + js[close_match.end():]

    if not is_menu_mod_patched(js):
        raise TabCopyUnsupported("Patched menu mod failed self-verification")
    return js


def patch_tab_js(source: str, menu_mod: str) -> str:
    source = source.replace("\r\n", "\n")
    js = rewrite_tab_menu_overlay(source, menu_mod)
    if is_tab_copy_gesture_present(js):
        return js

    js, win_fn = ensure_herdr_imports(js, ("panes", "notify", "window"))
    js = insert_tab_address(js)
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


def inspect_layout(home: Path, layout_name: str) -> tuple[dict, dict, str, str, str, str]:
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
    menu_mod = check_name(find_tab_menu_mod(tab_js))
    menu_path = home / "mods" / menu_mod / "main.js"
    if not menu_path.is_file():
        raise TabCopyUnsupported(f"Menu mod file not found: {menu_path}")
    menu_js = menu_path.read_text(encoding="utf-8")
    return tree, tabs_block, tab_mod, tab_js, menu_mod, menu_js


def recorded_original_layout(record: dict, tree: dict | None = None) -> str | None:
    saved = record.get("original_layout")
    if isinstance(saved, str) and saved:
        return saved
    cloned = (tree or {}).get("cloned_from")
    source = cloned.get("name") if isinstance(cloned, dict) else None
    return source if isinstance(source, str) and source else None


def tab_copy_status(state: Path, run_fn: Callable[[list[str]], str], app_bin: str,
                    home: Path | None = None) -> dict:
    home = home or app_home()
    record = field.read_json(state / "tab-copy.json", {})
    status = read_app_status(run_fn, app_bin)
    if status is None:
        raise RuntimeError("Herdr desktop status did not report an active layout")
    active_layout = status["layout"]
    if record.get("active_layout") != active_layout:
        record = {"disabled": record.get("disabled", False)}
    shipped_layouts, shipped_mods = shipped_inventory(home)
    try:
        tree, _, tab_mod, tab_js, menu_mod, menu_js = inspect_layout(home, active_layout)
    except TabCopyUnsupported as exc:
        return {
            "enabled": False,
            "disabled": bool(record.get("disabled")),
            "active_layout": active_layout,
            "original_layout": recorded_original_layout(record),
            "reason": str(exc),
        }
    enabled = (
        active_layout not in shipped_layouts
        and tab_mod not in shipped_mods
        and menu_mod not in shipped_mods
        and is_tab_mod_patched(tab_js, menu_mod)
        and is_menu_mod_patched(menu_js)
    )
    original = recorded_original_layout(record, tree) if enabled else None
    result = {
        "enabled": enabled,
        "disabled": bool(record.get("disabled")),
        "active_layout": active_layout,
        "original_layout": original,
        "tab_mod": tab_mod,
        "menu_mod": menu_mod,
    }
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
    tree, _, source_tab_mod, tab_js, source_menu_mod, menu_js = inspect_layout(home, active_layout)

    if (active_layout not in shipped_layouts
            and source_tab_mod not in shipped_mods
            and source_menu_mod not in shipped_mods
            and is_tab_mod_patched(tab_js, source_menu_mod)
            and is_menu_mod_patched(menu_js)):
        if record.get("disabled") and not auto:
            record["disabled"] = False
            field.write_json(state / "tab-copy.json", record)
        original = recorded_original_layout(record if record.get("active_layout") == active_layout else {}, tree)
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

    # Personal mods can be shared by several layouts. Patch only new clones.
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
            "original_layout": active_layout,
            "active_layout": target_layout,
            "tab_mod": planned_tab,
            "menu_mod": planned_menu,
        }
        field.write_json(state / "tab-copy.json", saved)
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
        "revert_command": f"herdr-app do layout.switch --name {active_layout}",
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
            if (current["enabled"] and
                    (current["active_layout"] != record.get("active_layout")
                     or (current["tab_mod"] == record.get("tab_mod")
                         and current["menu_mod"] == record.get("menu_mod")))):
                target = current["original_layout"]
            elif current["disabled"] and current["active_layout"] == record.get("original_layout"):
                return {"status": "reverted", "active_layout": current["active_layout"], "disabled": True}
    if not target:
        raise RuntimeError("No matching active copy. Pass --layout <name> to select a layout")
    app_fn("layout.switch", name=check_name(target))
    if run_fn is not None:
        after = read_app_status(run_fn, app_bin)
        if not after or after["layout"] != target:
            raise RuntimeError("Herdr did not confirm the requested layout")
    record["disabled"] = True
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
