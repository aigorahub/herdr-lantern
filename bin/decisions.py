"""The decisions-only Field Status view and the decisions file Lantern keeps for it."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import field_status as field

FILE = "decisions.json"
SETTING = "HELPER_DECISIONS_FOR"
UNREADABLE = "Can't read decisions; ask Lantern."


def present(path: Path) -> bool:
    """Whether a path exists. Unlike os.path.lexists, a permission error raises instead of reading as absent."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def read_items(path: Path) -> list:
    """Return the saved items as written. Raise ValueError or OSError when the file itself can't be read."""
    if not present(path):
        return []
    # A dangling link, a directory, or a FIFO (which would block the read) is a problem, not an empty list.
    if not path.is_file():
        raise ValueError("decisions.json is not a regular file")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except RecursionError:
        raise ValueError("decisions.json is nested too deeply") from None
    items = data.get("decisions") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError("decisions must be a list")
    return items


def since_text(value: object, now: datetime) -> str:
    try:
        local, today = field.eastern(field.parse_schedule_time(value)), field.eastern(now)
    except (TypeError, ValueError, OverflowError):
        return ""  # An odd time drops only the time, never the decision.
    if local.date() == today.date():
        return "since " + local.strftime("%I:%M %p").lstrip("0")
    day = f"{local:%b} {local.day}"
    return f"since {day}" if local.year == today.year else f"since {day}, {local.year}"


def view(state_dir: Path, name: str, now: datetime, colors: bool, width: int) -> str:
    """Render the date and time, then the numbered decisions. Never raises for a bad file."""
    width = max(20, width)
    stamp = field.eastern(now).strftime("%a %b %d, %Y · %I:%M %p ET")
    lines = [stamp if len(stamp) <= width else field.eastern(now).strftime("%b %d %I:%M %p ET"), "",
             field.color(f"Decisions for {name}", "purple", colors)]
    try:
        items = read_items(state_dir / FILE)
    except Exception:  # Any failure to check or read the file must never read as "Nothing needs you".
        lines.append(field.color(UNREADABLE, "red", colors))
        return "\n".join(lines) + "\n"
    shown, skipped = [], 0
    for item in items:
        ask = item.get("ask") if isinstance(item, dict) else None
        ask = field.clean(ask, 240) if isinstance(ask, str) else ""
        if not ask:
            skipped += 1
            continue
        source = item.get("from")
        source = field.clean(source, 60) if isinstance(source, str) else ""
        shown.append((ask, " · ".join(filter(None, (source, since_text(item.get("since"), now))))))
    if not shown and not skipped:
        lines.append("Nothing needs you")
    for number, (ask, detail) in enumerate(shown, 1):
        prefix = f"{number}. "
        indent = " " * len(prefix)
        for part in field.wrap_cells(ask, width - len(prefix)):
            lines.append(prefix + part)
            prefix = indent
        if detail:
            lines.append(indent + detail)
    if skipped:
        more = "1 more decision" if skipped == 1 else f"{skipped} more decisions"
        lines.append(field.color(f"{more} can't be read; ask Lantern.", "red", colors))
    return "\n".join(lines) + "\n"


def config_path(state_dir: Path) -> Path:
    import desktop
    import kata_runtime

    home = state_dir / "home.json"
    if present(home) and not home.is_file():
        raise ValueError("home.json is not a regular file")
    record = field.read_json(home, {})
    # Homes opened before the config path was recorded use the default directory.
    if "config" not in record:
        return desktop.config_dir() / "helper.conf"
    directory = kata_runtime.home_config_dir(record)
    if directory is None:
        raise ValueError("invalid config path in home.json")
    return directory / "helper.conf"


class Person:
    """HELPER_DECISIONS_FOR, read fresh on every redraw. A failed read keeps the last view."""

    def __init__(self, state_dir: Path):
        self.state_dir = state_dir
        self.name = ""

    def __call__(self) -> str:
        import kata_runtime
        try:
            path = config_path(self.state_dir)
            if present(path):
                if not path.is_file():
                    raise ValueError("helper.conf is not a regular file")
                # The shell parser can report an empty config when input redirection fails.
                with path.open("rb"):
                    pass
            self.name = field.clean(kata_runtime.read_settings(path).get(SETTING, ""), 40)
        except Exception:  # Any failure keeps the last mode read successfully.
            pass
        return self.name


def change(state_dir: Path, operation: str, ident: str, ask: str | None = None, source: str = "",
           since: str = "", first: bool = False) -> None:
    if not ident.strip():
        raise ValueError("decision id must not be empty")
    path = state_dir / FILE
    with field.state_lock(state_dir):
        try:
            # Refuse to rewrite a file this command can't read, so a hand edit is never lost.
            items = read_items(path)
        except (OSError, ValueError) as exc:
            raise ValueError(f"{path} is unreadable; fix or remove it first ({exc})") from None
        index = next((i for i, item in enumerate(items) if isinstance(item, dict) and item.get("id") == ident), None)
        if operation == "clear":
            if index is None:
                return
            items.pop(index)
        else:
            ask = field.clean(ask, None)
            if not ask:
                raise ValueError("decision set requires the ask")
            if since:
                stamp = field.parse_schedule_time(since).isoformat()
            elif index is not None and isinstance(items[index].get("since"), str):
                stamp = items[index]["since"]
            else:
                stamp = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
            item = {"id": ident, "ask": ask, "from": field.clean(source, None), "since": stamp}
            if index is not None:
                items.pop(index)
            items.insert(0 if first else len(items) if index is None else index, item)
        field.write_json(path, {"decisions": items})
