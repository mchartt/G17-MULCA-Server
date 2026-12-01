"""
Digest: what changed in the project, told in a Discord or Slack channel.

Why (group chat 30/11): a member who works on Discord or Slack does not see
what happens on the web space's board, where a deadline can be moved or a
task given to someone by hand, with no card and no chat line. So, once per
interval, each linked Discord or Slack channel gets one short message with
what changed since its last digest, and a pointer to the web space for the
details. Nothing changed: nothing is posted.

How:
  - `snapshot(state)` keeps, per task, the few fields a digest talks about
    (title, owner, due date, status) and the ids of the decisions. It is
    saved in the group's store (a setting per channel), so a restart neither
    repeats nor loses a change.
  - `changes(before, state)` compares the saved snapshot with the plan now:
    new tasks, new owner, moved or new due date, done, blocked, removed
    tasks, new decisions. Read from disk, no model call, so it never invents
    anything (like catchup.py).
  - `digest_text(...)` writes it in the group's language (English or
    Italian), at most MAX_LINES lines.
  - `DigestTimer` looks every POLL_SECONDS while the channel's session is
    open; off unless MUCA_COORDINATOR_DIGEST_HOURS is set (settings.py).
    The first look only saves the snapshot: the first digest tells what
    changed after Cadence started watching, not the whole plan.

Only Discord and Slack channels linked to a web space get it: the web space
shows the board itself, and an unlinked channel has no board elsewhere.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from .wording import italian

logger = logging.getLogger(__name__)

POLL_SECONDS = 10 * 60
FIRST_LOOK_SECONDS = 90
MAX_LINES = 8
MARK_PREFIX = "digest:"
SNAPSHOT_PREFIX = "digest_snapshot:"


def snapshot(state: Any) -> dict[str, Any]:
    """The fields a digest compares, as plain JSON-able data."""
    return {
        "tasks": {
            t.task_id: {
                "title": t.title,
                "owner": t.owner_id,
                "due": t.due_date.isoformat() if t.due_date else None,
                "status": str(getattr(t.status, "value", t.status)),
            }
            for t in state.tasks
        },
        "decisions": [d.decision_id for d in state.decisions],
    }


def changes(before: dict[str, Any], state: Any) -> list[dict[str, Any]]:
    """What changed from `before` (a snapshot) to `state`, in plan order."""
    now = snapshot(state)
    old_tasks: dict[str, dict] = before.get("tasks", {})
    found: list[dict[str, Any]] = []
    for task_id, task in now["tasks"].items():
        old = old_tasks.get(task_id)
        title = task["title"]
        if old is None:
            found.append({"kind": "added", "title": title, "owner": task["owner"], "due": task["due"]})
            continue
        if task["status"] != old["status"]:
            if task["status"] == "done":
                found.append({"kind": "done", "title": title, "owner": task["owner"]})
            elif task["status"] == "blocked":
                found.append({"kind": "blocked", "title": title, "owner": task["owner"]})
        if task["owner"] != old["owner"] and task["status"] != "done":
            found.append({"kind": "owner", "title": title, "owner": task["owner"]})
        if task["due"] != old["due"] and task["status"] != "done":
            found.append({"kind": "due", "title": title, "due": task["due"], "was": old["due"]})
    for task_id, old in old_tasks.items():
        if task_id not in now["tasks"]:
            found.append({"kind": "removed", "title": old["title"]})
    seen = set(before.get("decisions", []))
    for decision in state.decisions:
        if decision.decision_id not in seen:
            found.append({"kind": "decision", "question": decision.question, "choice": decision.choice})
    return found


def _day(iso: str | None, it: bool) -> str:
    if not iso:
        return "nessuna data" if it else "no date"
    year, month, day = iso.split("-")
    months_en = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    months_it = ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"]
    return f"{int(day)} {(months_it if it else months_en)[int(month) - 1]}"


def _line(change: dict[str, Any], name: Callable[[int | None], str], it: bool) -> str:
    kind = change["kind"]
    title = change.get("title", "")
    if kind == "added":
        owner = f" ({name(change['owner'])})" if change.get("owner") is not None else ""
        due = f", {'entro il' if it else 'due'} {_day(change['due'], it)}" if change.get("due") else ""
        return f"{'Nuovo task' if it else 'New task'}: “{title}”{owner}{due}"
    if kind == "done":
        return f"{'Fatto' if it else 'Done'}: “{title}”"
    if kind == "blocked":
        return f"{'Bloccato' if it else 'Blocked'}: “{title}”"
    if kind == "owner":
        if change.get("owner") is None:
            return f"“{title}” {'non ha più un responsabile' if it else 'has no owner now'}"
        return f"“{title}” {'ora è di' if it else 'now belongs to'} {name(change['owner'])}"
    if kind == "due":
        if not change.get("due"):
            return f"“{title}”: {'scadenza tolta' if it else 'deadline removed'}"
        was = f" ({'era' if it else 'was'} {_day(change['was'], it)})" if change.get("was") else ""
        return f"“{title}”: {'scadenza' if it else 'deadline'} {_day(change['due'], it)}{was}"
    if kind == "removed":
        return f"{'Tolto dal piano' if it else 'Removed from the plan'}: “{title}”"
    if kind == "decision":
        return f"{'Decisione' if it else 'Decision'}: {change['question']} → {change['choice']}"
    return ""


def digest_text(found: list[dict[str, Any]], name: Callable[[int | None], str], *, it: bool) -> str:
    """The message: a heading, at most MAX_LINES lines, a pointer to the web space."""
    lines = [line for line in (_line(c, name, it) for c in found) if line]
    more = len(lines) - MAX_LINES
    shown = lines[:MAX_LINES]
    head = "Aggiornamenti sul progetto dall'ultimo riepilogo:" if it else "Project updates since the last digest:"
    body = "\n".join(f"• {line}" for line in shown)
    if more > 0:
        body += f"\n• {'e altri' if it else 'and'} {more} {'cambiamenti' if it else 'more changes'}"
    tail = "Tutti i dettagli nello spazio web di Cadence." if it else "All the details are in Cadence's web space."
    return f"{head}\n{body}\n{tail}"


def load_snapshot(raw: str) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


class DigestTimer:
    """Looks every POLL_SECONDS; `run` posts the digest when it is due."""

    def __init__(
        self,
        *,
        interval_seconds: float,
        run: Callable[[], Awaitable[bool]],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._interval = interval_seconds
        self._run = run
        self._sleep = sleep
        self._task: asyncio.Task | None = None

    @property
    def interval(self) -> float:
        return self._interval

    def start(self) -> None:
        if self._interval > 0 and self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _loop(self) -> None:
        await self._sleep(FIRST_LOOK_SECONDS)
        while True:
            try:
                await self._run()
            except Exception:  # project rule: a coordinator error never breaks the chat
                logger.exception("digest failed")
            await self._sleep(POLL_SECONDS)


async def run_digest(
    *,
    conversation_id: str,
    linked: bool,
    store: Any,
    interval_seconds: float,
    busy: Callable[[], str],
    names: Callable[[], dict[int, str]],
    language: Callable[[], Awaitable[str]],
    say: Callable[[str], Awaitable[None]],
    clock: Callable[[], float] = time.time,
) -> bool:
    """
    One look for one channel. True when a digest was posted.

    The snapshot moves only when the look is complete: a busy channel (a card
    being drafted, the opener listening) waits for the next look and loses
    nothing.
    """
    if interval_seconds <= 0 or not linked:
        return False
    if not (conversation_id.startswith("channel:") or conversation_id.startswith("slack:")):
        return False
    mark_name = MARK_PREFIX + conversation_id
    snapshot_name = SNAPSHOT_PREFIX + conversation_id
    now = clock()
    state = await store.load_state()
    before = load_snapshot(await store.setting(snapshot_name))
    mark = await store.mark(mark_name)
    if before is None or mark is None:
        # First look: start watching from here.
        await store.save_setting(snapshot_name, json.dumps(snapshot(state)))
        await store.save_mark(mark_name, 0, now)
        return False
    if now - mark[1] < interval_seconds:
        return False
    found = changes(before, state)
    if not found:
        await store.save_setting(snapshot_name, json.dumps(snapshot(state)))
        await store.save_mark(mark_name, 0, now)
        return False
    if busy():
        return False
    roster = names()
    members = {m.member_id: m.display_name for m in state.members}

    def name(member_id: int | None) -> str:
        if member_id is None:
            return "?"
        return roster.get(member_id) or members.get(member_id) or "a member"

    sample = " ".join(t.title for t in state.tasks)
    it = italian(await language(), sample)
    await say(digest_text(found, name, it=it))
    await store.save_setting(snapshot_name, json.dumps(snapshot(state)))
    await store.save_mark(mark_name, 0, now)
    return True
