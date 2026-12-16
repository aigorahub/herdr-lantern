"""Check the events emitted by supported personal Desktop mods."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import desktop_tab_copy as copy

MENU = '''import { panes, props, run, closeOverlay } from "herdr";
function items(p) {
  const tg = p.target;
  switch (p.tab) {
    case "tab": {
      const address = tg.id;
      if (!panes().some(p => p.tab === address && p.terminal)) {
        return [
          ["New", "tab.new"], ["Close", "tab.close"],
        ];
      }
      return [
        ["New", "tab.new"], ["Close", "tab.close"],
      ];
    }
  }
}
function shortcut(name, args) { return ""; }
class Menu {
  choose(i, cx) {
    const it = items(props(), this.git)[i];
    closeOverlay(props().overlay);
    run(it[1], it[2]);
  }
  render() {
    const list = items(props(), this.git);
    this.enter = () => this.choose(this.at, cx);
    return list.map((it, i) => () => this.choose(i,cx));
  }
}
'''

TABS = '''import { panes, openOverlay, run, window } from "herdr";
function tab(c) {
  const own = panes().filter(p => p.tab === c.id && p.terminal);
  const mac = window()?.platform === "macos";
  return div()
    .on_mouse_down("left", (e, cx) => {
      cx.stop_propagation(); this.pressed = c.id;
      if (e.click_count === 2) run("tab.rename", { id: c.id });
    })
    .on_mouse_up("left", () => { run("tab.select", { id: c.id }); })
    .on_mouse_down("right", (e, cx) => {
      if (e.modifiers.alt) { cx.write_to_clipboard(c.name); return; }
      openOverlay({ mod: "menu", props: { tab: "tab", target: { id: c.id } } });
    });
}
'''


def events(script, exercise):
    source = '''
const calls = [], run = cmd => calls.push(cmd), notify = () => {}, closeOverlay = () => {};
const cx = {stop_propagation() {}, write_to_clipboard: s => calls.push(s)};
const props = () => ({tab:"tab", target:{id:"tb1"}}), window = () => ({platform:"macos"});
let shown = [{tab:"tb1", terminal:"t2"}, {tab:"tb1", terminal:"t7", focused:true}];
const panes = () => shown;
''' + script.split("\n", 1)[1] + exercise + '\nconsole.log(JSON.stringify(calls));'
    proc = subprocess.run(["node", "-"], input=source, capture_output=True, encoding="utf-8", timeout=10)
    if proc.returncode:
        raise AssertionError(proc.stderr)
    return json.loads(proc.stdout)


PRIOR = '''import { panes, props, run, closeOverlay } from "herdr";
function items(p, git) {
  const tg = p.target;
  switch (p.tab) {
    case "tab": {
      const own = panes().filter(p => p.tab === tg.id && p.terminal);
      const address = (own.find(p => p.focused) ?? own[0])?.terminal;
      return [
        ...(address ? [["Copy terminal ID", "copy", { address }]] : []),
        ["New", "tab.new"], ["Close", "tab.close"],
      ];
    }
  }
}
class Menu {
  choose(i, cx) {
    const it = items(props(), this.git)[i];
    if (!it) return;
    closeOverlay(props()?.overlay);
    if (it[1] === "copy") { cx.write_to_clipboard(it[2].address); }
    else run(it[1], it[2]);
  }
  render() {
    const list = items(props(), this.git);
    this.enter = () => this.choose(this.at,cx);
    return list.map((it, i) => () => this.choose(i,cx));
  }
}
'''


INLINE_LOOKUP = """const own = panes().filter(p => p.tab === c.id && p.terminal);
        const address = (own.find(p => p.focused) ?? own[0])?.terminal;"""
INLINE_TABS = TABS.replace('this.pressed = c.id;', '''
      this.copyPress = Boolean(e.modifiers.platform);
      if (this.copyPress) {
        ''' + INLINE_LOOKUP + '''
        if (address) cx.write_to_clipboard(address);
        return;
      }''').replace('() => { run("tab.select"', '''() => {
      if (this.copyPress) return;
      run("tab.select"''')

COMMAND_CLICK = '''
const handlers = {on_mouse_down(button, f) { this[button] = f; return this; },
                  on_mouse_up(button, f) { this.up = f; return this; }};
function div() { return handlers; }
tab.call({}, {id:"tb1",name:"Editor"});
handlers.left({modifiers:{platform:true}}, cx);
handlers.up({}, cx);
'''


class TabCopyTests(unittest.TestCase):
    def test_tab_popup_ignores_examples_and_refuses_two_live_targets(self):
        popup = next(line.strip() for line in INLINE_TABS.splitlines() if "openOverlay({" in line)
        example = popup.replace('"menu"', '"example"')
        for prefix in ("// " + example, "const example = `" + example + "`;", "/* " + example + " */"):
            with self.subTest(prefix=prefix):
                source = INLINE_TABS.replace(popup, prefix + "\n      " + popup)
                self.assertEqual(copy.find_tab_menu_mod(source), "menu")
                patched = copy.patch_tab_js(source, "my-menu")
                self.assertIn(prefix, patched)
                if shutil.which("node"):
                    self.assertEqual(events(patched, COMMAND_CLICK + '''
function openOverlay(options) { calls.push(options.mod); }
handlers.right({modifiers:{}}, cx);
'''), ["t7", "my-menu"])
        duplicate = INLINE_TABS.replace(popup, "if (e.modifiers.shift) " + example + " else " + popup)
        with self.assertRaises(copy.TabCopyUnsupported):
            copy.patch_tab_js(duplicate, "my-menu")

    def test_only_the_live_herdr_import_can_supply_panes_and_notify(self):
        statement = MENU.splitlines()[0]
        alias = MENU.replace("panes,", "panes as getPanes,").replace("panes()", "getPanes()")
        for prefix in ("// " + statement, "const example = '" + statement + "';"):
            with self.subTest(prefix=prefix):
                with self.assertRaises(copy.TabCopyUnsupported):
                    copy.patch_menu_js(prefix + "\n" + alias)
                patched = copy.patch_menu_js(prefix + "\n" + MENU)
                self.assertTrue(patched.startswith(prefix + "\n"))
                self.assertIn("notify", patched.splitlines()[1])
        with self.assertRaises(copy.TabCopyUnsupported):
            copy.patch_menu_js('import { spaces } from "herdr";\n' + MENU)

    def test_braced_case_with_missing_or_conflicting_bindings_is_rejected(self):
        renamed = MENU.replace("tg", "target")
        shadowed = MENU.replace('case "tab": {', 'case "tab": { const tg = p.other;')
        helper = MENU.replace("const address = tg.id;", "const tabAddress = tg.id; const address = tabAddress;")
        alias = MENU.replace("import { panes,", "import { panes as getPanes,").replace("panes()", "getPanes()")
        for name, source in (("renamed", renamed), ("shadowed", shadowed),
                             ("local tabAddress", helper), ("aliased panes", alias)):
            with self.subTest(binding=name), self.assertRaises(copy.TabCopyUnsupported):
                copy.patch_menu_js(source)

    def test_personal_copy_command_is_not_taken_over_by_terminal_copy(self):
        source = MENU.replace('["New", "tab.new"]', '["Copy name", "copy", { text: tg.id }]').replace(
            "run(it[1], it[2]);", 'if (it[1] === "copy") cx.write_to_clipboard(it[2].text); else run(it[1], it[2]);')
        if shutil.which("node"):
            self.assertEqual(events(source, "new Menu().render()[0]();"), ["tb1"])
        stale = PRIOR.replace('["New", "tab.new"]', '["Copy name", "copy", { text: tg.id }]')
        for name, menu in (("new", source), ("upgrade", stale)):
            with self.subTest(menu=name), self.assertRaises(copy.TabCopyUnsupported):
                copy.patch_menu_js(menu)

    def test_upgrade_cannot_use_render_locals_in_separate_selection_handlers(self):
        enter = PRIOR.replace("this.enter = () => this.choose(this.at,cx);", "").replace(
            "render() {", "enter() { this.choose(this.at,cx); }\n  render() {")
        click = PRIOR.replace("() => this.choose(i,cx)", "() => this.click(i,cx)").replace(
            "render() {", "click(i,cx) { this.choose(i,cx); }\n  render() {")
        outside_map = PRIOR.replace("() => this.choose(i,cx)", "() => click(i)").replace(
            "return list.map", "const click = i => this.choose(i,cx);\n    return list.map")
        indirect = PRIOR.replace("() => this.choose(i,cx)", "this.choose.bind(this, i, cx)")
        alias = PRIOR.replace("this.enter = () => this.choose", "const self = this; this.enter = () => self.choose")
        optional = PRIOR.replace("this.choose(this.at,cx)", "this?.choose(this.at,cx)")
        computed = PRIOR.replace("this.choose(this.at,cx)", 'this["cho" + "ose"](this.at,cx)')
        template = PRIOR.replace("this.choose(this.at,cx)", "`action ${this.choose(this.at,cx)}`")
        shadow_item = PRIOR.replace("() => this.choose(i,cx)", "(it) => this.choose(i,cx)")
        shadow_index = PRIOR.replace("() => this.choose(i,cx)", "(i = 1) => this.choose(i,cx)")
        shadow_list = PRIOR.replace("this.enter = () =>", "this.enter = (list = []) =>")
        uses_index = PRIOR.replace("if (!it) return;", "if (!it) return; this.at = i;")
        second_arg = PRIOR.replace("this.enter = () => this.choose(this.at,cx);", "").replace(
            "this.choose(i,cx));", "this.choose(i,cx), this.enter = (i = this.at) => this.choose(i,cx));")
        for name, source in (("enter", enter), ("click", click), ("outside map", outside_map),
                             ("alias", alias), ("optional", optional), ("computed", computed), ("template", template),
                             ("shadow item", shadow_item), ("shadow index", shadow_index), ("shadow list", shadow_list),
                             ("indirect click", indirect), ("uses index", uses_index), ("map thisArg", second_arg)):
            with self.subTest(handler=name):
                if shutil.which("node"):
                    self.assertEqual(events(source, '''
const menu = new Menu(), choices = menu.render();
choices[1]();
menu.at = 1;
menu.enter();
'''), ["tab.new", "tab.new"])
                with self.assertRaises(copy.TabCopyUnsupported):
                    copy.patch_menu_js(source)

    def test_upgrade_installed_copy_keeps_originals_and_binds_mouse_and_enter(self):
        # Older menus could submit an index after the optional copy row had vanished.
        generated = PRIOR.replace('''choose(i, cx) {
    const it = items(props(), this.git)[i];''', '''choose(itemOrIndex, cx) {
    const it = Array.isArray(itemOrIndex) ? itemOrIndex : items(props(), this.git)[itemOrIndex];''')
        tabs = INLINE_TABS.replace('mod: "menu"', 'mod: "my-menu"')
        cases = (
            ("personal", PRIOR, True, "my-main"),
            ("managed", generated, False, "main"),
            ("displaced", generated, True, "main"),
            ("duplicate", generated, True, "my-main-copy"),
        )
        for case, menu, auto, original in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                state = home / "state"
                state.mkdir()
                layout = home / "layouts/my-main.json"
                layout.parent.mkdir()
                layout.write_text(json.dumps({"id": "tabs", "type": "block", "content": {"mod": "my-tabs"},
                                              "cloned_from": {"name": "main"}}))
                if case == "duplicate":
                    # Desktop's Duplicate layout keeps both mod references.
                    tree = json.loads(layout.read_text())
                    tree.update(cloned_from={"name": "my-main"}, theme="moss")
                    layout = layout.with_name("my-main-copy.json")
                    layout.write_text(json.dumps(tree))
                for name, source in (("my-menu", menu), ("my-tabs", tabs)):
                    folder = home / "mods" / name
                    folder.mkdir(parents=True)
                    (folder / "main.js").write_text(source, encoding="utf-8")
                originals = {f: f.read_bytes() for f in home.rglob("*") if f.is_file()}
                if case in ("managed", "duplicate"):
                    (state / "tab-copy.json").write_text(json.dumps({
                        "active_layout": "my-main", "original_layout": "main",
                        "tab_mod": "my-tabs", "menu_mod": "my-menu", "disabled": False}))
                elif case == "displaced":
                    # Older Lantern kept only the second install's record.
                    (state / "tab-copy.json").write_text(json.dumps({
                        "active_layout": "my-terminals", "original_layout": "terminals",
                        "tab_mod": "my-terminals-bar", "menu_mod": "menu-lantern", "disabled": False}))
                active = {"layout": layout.stem}

                def run(argv):
                    if argv[1] == "status":
                        return json.dumps(active)
                    self.assertEqual(argv[1], "check")
                    self.assertTrue((Path(argv[2]) / "main.js").exists())
                    return "ok"

                def app(command, **args):
                    if command == "mod.clone":
                        shutil.copytree(home / "mods" / args["name"], home / "mods" / args["as"])
                    elif command == "layout.clone":
                        tree = json.loads(layout.read_text())
                        tree["cloned_from"] = {"name": args["name"]}
                        layout.with_name(args["as"] + ".json").write_text(json.dumps(tree))
                        active["layout"] = args["as"]
                    else:
                        self.assertEqual(command, "layout.switch")
                        active["layout"] = args["name"]
                    return {"ok": True}

                stale = copy.tab_copy_status(state, run, "app", home)
                self.assertFalse(copy.is_menu_mod_patched(menu))
                self.assertFalse(stale["enabled"])
                self.assertTrue(stale["needs_update"])
                if auto:
                    self.assertEqual(copy.auto_enable_tab_copy(state, run, app, "app", home), [])
                else:
                    self.assertEqual(copy.enable_tab_copy(state, run, app, "app", home)["status"], "enabled")
                current = copy.tab_copy_status(state, run, "app", home)
                self.assertTrue(current["enabled"])
                self.assertEqual(current["original_layout"], original)
                self.assertNotEqual(current["active_layout"], "my-main")
                self.assertNotEqual(current["active_layout"], layout.stem)
                for path, content in originals.items():
                    self.assertEqual(path.read_bytes(), content)
                self.assertEqual(copy.enable_tab_copy(state, run, self.fail, "app", home)["status"], "already_enabled")
                if shutil.which("node"):
                    bar = (home / "mods" / current["tab_mod"] / "main.js").read_text(encoding="utf-8")
                    self.assertEqual(events(bar, COMMAND_CLICK), ["t7"])
                    self.assertEqual(events(bar, '''
shown = [{tab:"tb1", terminal:null, mod:"files", focused:true}, {tab:"tb1", terminal:"t2"}];
''' + COMMAND_CLICK), ["t2"])
                    script = (home / "mods" / current["menu_mod"] / "main.js").read_text(encoding="utf-8")
                    self.assertEqual(events(script, '''
const menu = new Menu(), choices = menu.render();
shown = [];
choices[0]();
choices[1]();
menu.at = 1;
menu.enter();
'''), ["t7", "tab.new", "tab.new"])
                copy.revert_tab_copy(state, app, run_fn=run, app_bin="app", home=home)
                self.assertEqual(active["layout"], original)

    def test_clipboard_outside_the_last_case_or_left_click_is_not_a_terminal_action(self):
        other = 'function other(p,cx) { cx.write_to_clipboard(p.terminal); return "Copy terminal ID";\n}'
        self.assertFalse(copy.is_menu_mod_patched(MENU + other))
        self.assertFalse(copy.is_tab_copy_gesture_present(TABS))

    def test_unfocused_lookup_or_unguarded_mouse_up_prevents_tab_upgrade(self):
        first = "const address = panes().find(p => p.tab === c.id && p.terminal)?.terminal;"
        previous = TABS.replace("this.pressed = c.id;", """
          if (e.modifiers.platform) {
            const address = panes().find(p => p.tab === c.id && p.terminal)?.terminal;
            if (address) cx.write_to_clipboard(address);
            return;
          }""")
        for name, source in (("previous", previous), ("first", INLINE_TABS.replace(INLINE_LOOKUP, first)),
                             ("mod", INLINE_TABS.replace(" && p.terminal", "")),
                             ("select", INLINE_TABS.replace("if (this.copyPress) return;", ""))):
            with self.subTest(handler=name):
                self.assertFalse(copy.is_tab_copy_gesture_present(source))
                with self.assertRaises(copy.TabCopyUnsupported):
                    copy.patch_tab_js(source, "my-menu")

    def test_inline_left_handler_copies_the_terminal_without_a_named_helper(self):
        self.assertTrue(copy.is_tab_copy_gesture_present(INLINE_TABS))
        unrelated = INLINE_TABS.replace(
            INLINE_LOOKUP,
            "const address = c.name; const own = panes().filter(p => p.tab === c.id && p.terminal);")
        self.assertFalse(copy.is_tab_copy_gesture_present(unrelated))

        wrong_tab = INLINE_TABS.replace(
            INLINE_LOOKUP,
            "const own = panes().filter(p => p.tab === c.id); "
            "const address = panes().find(p => p.focused)?.terminal;")
        self.assertFalse(copy.is_tab_copy_gesture_present(wrong_tab))

    def test_menu_copying_the_active_tab_does_not_count_as_the_target_tab(self):
        wrong_action = PRIOR.replace("cx.write_to_clipboard(it[2].address);",
                                     "const address = panes().find(p => p.focused).terminal; "
                                     "cx.write_to_clipboard(address);")
        shadowed = PRIOR.replace('if (it[1] === "copy")', '{ const it = items(props(), this.git)[0]; '
                                 'if (it[1] === "copy")').replace("else run(it[1], it[2]);", "else run(it[1], it[2]); }")
        reassigned = PRIOR.replace("const address", "let address").replace(
            "return [", "address = panes().find(p => p.focused)?.terminal; return [")
        changed_list = PRIOR.replace("const own", "let own").replace(
            "const address", "own = panes(); const address")
        hidden = PRIOR.replace("...(address ?", "...(() => { const address = tg.id; return address ?").replace(
            ": []),", ": []; })(),")
        for name, source in (("focused pane", wrong_action), ("shadowed item", shadowed),
                             ("reassigned", reassigned), ("changed list", changed_list), ("shadowed address", hidden),
                             ("mod", PRIOR.replace(" && p.terminal", ""))):
            with self.subTest(source=name), self.assertRaises(copy.TabCopyUnsupported):
                copy.patch_menu_js(source)
        patched = copy.patch_menu_js(MENU)
        active = patched.replace("const address = tabAddress(tg.id);",
                                 "const own = panes().filter(p => p.tab === tg.id); "
                                 "const address = panes().find(p => p.focused)?.terminal;")
        self.assertFalse(copy.is_menu_mod_patched(active))
        wrong_helper = patched.replace("p.tab === tabId", "p.focused")
        self.assertFalse(copy.is_menu_mod_patched(wrong_helper))
        with self.assertRaises(copy.TabCopyUnsupported):
            copy.patch_menu_js(wrong_helper)

    def test_unfamiliar_selection_handler_is_rejected(self):
        with self.assertRaises(copy.TabCopyUnsupported):
            copy.patch_menu_js(MENU.replace("this.choose(this.at, cx)", "this.choose(this.index(), cx)"))

    @unittest.skipUnless(shutil.which("node"), "Node required to dispatch mod events")
    def test_nested_return_and_address_binding_preserve_the_rendered_choice(self):
        patched = copy.patch_menu_js(MENU)
        self.assertEqual(events(patched, '''
const menu = new Menu(), choices = menu.render();
choices[0]();
shown = [{tab:"tb1", terminal:null, mod:"files"}];
choices[1]();
menu.at = 1;
menu.enter();
menu.render()[0]();
'''), ["t7", "tab.new", "tab.new", "tab.new"])

    @unittest.skipUnless(shutil.which("node"), "Node required to dispatch mod events")
    def test_personal_menu_can_already_have_an_address_variable(self):
        source = MENU[:MENU.index("      if (!panes")] + MENU[MENU.rindex("      return ["):]
        self.assertEqual(events(copy.patch_menu_js(source), "new Menu().render()[0]();"), ["t7"])

    @unittest.skipUnless(shutil.which("node"), "Node required to dispatch mod events")
    def test_unrelated_copy_does_not_replace_command_click_or_change_the_selected_tab(self):
        patched = copy.patch_tab_js(TABS, "my-menu")
        self.assertEqual(events(patched, COMMAND_CLICK + '''
handlers.right({modifiers:{alt:true}}, cx);
'''), ["t7", "Editor"])


if __name__ == "__main__":
    unittest.main()
