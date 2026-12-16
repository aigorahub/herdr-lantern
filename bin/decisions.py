"""The decisions-only Field Status view and the decisions file Lantern keeps for it."""
from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import field_status as field

FILE = "decisions.json"
SETTING = "HELPER_DECISIONS_FOR"
UNREADABLE = "Can't read decisions.json. Ask Lantern to fix it."


def load(path: Path) -> list[dict]:
    """Return the decisions in their saved order. Raise ValueError or OSError for a file that can't be trusted."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    data = json.loads(text)
    items = data.get("decisions") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError("decisions must be a list")
    decisions = []
    for item in items:
        if not isinstance(item, dict) or not all(isinstance(item.get(key), str) for key in ("id", "ask", "since")):
            raise ValueError("each decision needs an id, ask and since")
        source = item.get("from", "")
        if not isinstance(source, str):
            raise ValueError("decision from must be text")
        decision = {"id": field.clean(item["id"]), "ask": field.clean(item["ask"], 240),
                    "from": field.clean(source, 60), "since": field.parse_schedule_time(item["since"])}
        if not decision["id"] or not decision["ask"]:
            raise ValueError("decision id and ask must not be empty")
        decisions.append(decision)
    return decisions


def since_text(since: datetime, now: datetime) -> str:
    local, today = field.eastern(since), field.eastern(now)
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
        # Deep nesting and times near the calendar's ends fail here; the watcher must keep running.
        decisions = [(item["ask"], " · ".join(filter(None, (item["from"], since_text(item["since"], now)))))
                     for item in load(state_dir / FILE)]
    except (OSError, ValueError, OverflowError, RecursionError):
        lines.append(field.color(UNREADABLE, "red", colors))
        return "\n".join(lines) + "\n"
    if not decisions:
        lines.append("Nothing needs you")
    for number, (ask, detail) in enumerate(decisions, 1):
        prefix = f"{number}. "
        indent = " " * len(prefix)
        for part in field.wrap_cells(ask, width - len(prefix)):
            lines.append(prefix + part)
            prefix = indent
        lines.append(indent + detail)
    return "\n".join(lines) + "\n"


def config_path(state_dir: Path) -> Path:
    import desktop
    import kata_runtime

    # Homes opened before the config path was recorded use the default directory.
    directory = kata_runtime.home_config_dir(desktop.read_state(state_dir / "home.json"))
    return (directory or desktop.config_dir()) / "helper.conf"


class Person:
    """HELPER_DECISIONS_FOR from helper.conf, re-read only when the file changes because each read runs a shell."""

    def __init__(self, state_dir: Path):
        self.state_dir = state_dir
        self.stamp = None
        self.name = ""

    def __call__(self) -> str:
        try:
            path = config_path(self.state_dir)
        except (OSError, ValueError):
            return self.name
        try:
            info = path.stat()
            stamp = (path, info.st_mtime_ns, info.st_size)
        except OSError:
            stamp = (path, None, None)
        if stamp != self.stamp:
            import kata_runtime
            try:
                name = kata_runtime.read_settings(path).get(SETTING, "")
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                return self.name  # Keep the last view and read again next time.
            self.stamp, self.name = stamp, field.clean(name, 40)
        return self.name


def change(state_dir: Path, operation: str, ident: str, ask: str | None = None, source: str = "",
           since: str = "", first: bool = False) -> None:
    ident = field.clean(ident)
    if not ident:
        raise ValueError("decision id must not be empty")
    path = state_dir / FILE
    with field.state_lock(state_dir):
        try:
            # Refuse to rewrite a file this command can't read, so a hand edit is never lost.
            current = load(path)
        except (OSError, ValueError) as exc:
            raise ValueError(f"{path} is unreadable; fix or remove it first ({exc})") from None
        index = next((i for i, item in enumerate(current) if item["id"] == ident), None)
        if operation == "clear":
            if index is None:
                return
            current.pop(index)
        else:
            ask = field.clean(ask, 240)
            if not ask:
                raise ValueError("decision set requires the ask")
            if since:
                stamp = field.parse_schedule_time(since)
            elif index is not None:
                stamp = current[index]["since"]
            else:
                stamp = datetime.now(timezone.utc).replace(microsecond=0)
            item = {"id": ident, "ask": ask, "from": field.clean(source, 60), "since": stamp}
            if index is not None:
                current.pop(index)
            current.insert(0 if first else len(current) if index is None else index, item)
        field.write_json(path, {"decisions": [dict(item, since=item["since"].isoformat()) for item in current]})

