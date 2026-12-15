"""Check the events emitted by supported personal Desktop mods."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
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


class TabCopyTests(unittest.TestCase):
    def test_clipboard_outside_the_last_case_or_left_click_is_not_a_terminal_action(self):
        other = 'function other(p,cx) { cx.write_to_clipboard(p.terminal); return "Copy terminal ID";\n}'
        self.assertFalse(copy.is_menu_mod_patched(MENU + other))
        self.assertFalse(copy.is_tab_copy_gesture_present(TABS))

    def test_inline_left_handler_copies_the_terminal_without_a_named_helper(self):
        inline = TABS.replace("this.pressed = c.id;", """
          if (e.modifiers.platform) {
            const address = panes().find(p => p.tab === c.id && p.terminal)?.terminal;
            if (address) cx.write_to_clipboard(address);
            return;
          }""")
        self.assertTrue(copy.is_tab_copy_gesture_present(inline))
        unrelated = inline.replace(
            "const address = panes().find(p => p.tab === c.id && p.terminal)?.terminal;",
            "const address = c.name; const own = panes().filter(p => p.tab === c.id && p.terminal);")
        self.assertFalse(copy.is_tab_copy_gesture_present(unrelated))

        wrong_tab = inline.replace(
            "const address = panes().find(p => p.tab === c.id && p.terminal)?.terminal;",
            "const own = panes().filter(p => p.tab === c.id); "
            "const address = panes().find(p => p.focused)?.terminal;")
        self.assertFalse(copy.is_tab_copy_gesture_present(wrong_tab))

    def test_menu_copying_the_active_tab_does_not_count_as_the_target_tab(self):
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
        self.assertEqual(events(patched, '''
const handlers = {on_mouse_down(button, f) { this[button] = f; return this; },
                  on_mouse_up(button, f) { this.up = f; return this; }};
function div() { return handlers; }
tab.call({}, {id:"tb1",name:"Editor"});
handlers.left({modifiers:{platform:true}}, cx);
handlers.up({}, cx);
handlers.right({modifiers:{alt:true}}, cx);
'''), ["t7", "Editor"])


if __name__ == "__main__":
    unittest.main()
