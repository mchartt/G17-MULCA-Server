"""
LIVE: the nuance cases (nuance_corpus.py) with the real model, through the
production writers. Spends Azure credit (about 0.6 $ for `dev`).

    AZURE_OPENAI_ENDPOINT=... AZURE_OPENAI_API_KEY=... \
        python scripts/live_nuance_corpus.py dev|holdout out.jsonl [part of a name]

Not measured here: the Realtime judge, which decides whether a strategy is
tried at all. Ambient cases are run as if it were always wrong, so the real
rate of unwanted messages is lower than the one printed.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from collections import defaultdict
from contextvars import ContextVar

from live_conversation_corpus import DOCUMENTS, MATTEO, MEMBERS, STATE, TODAY, chat_lines
from nuance_corpus import CS9, CASES, Nuance

from muca_server.agents.openai.client_config import build_openai_client
from muca_server.cognition.coordination.idea import IdeaWriter
from muca_server.cognition.coordination.photo_request import look_request
from muca_server.cognition.coordination.plan_commands import ask_text
from muca_server.cognition.coordination.plan_writer import PlanWriter
from muca_server.cognition.coordination.proactive_writer import ProactiveWriter
from muca_server.cognition.coordination.writer import ProposalWriter

AT_ONCE = 4
PRICE = {"gpt-6.2-sol": (2.0, 0.2, 10.0), "gpt-6-luna": (0.10, 0.01, 0.50)}  # $ per million: input, cached, output

SHAPES = {
    "list": lambda t: len(re.findall(r"^- ", t, re.M)) >= 2,
    "steps": lambda t: len(re.findall(r"^\d+\. ", t, re.M)) >= 3,
    "table": lambda t: bool(re.search(r"^\|.*\|\s*\n\s*\|[-:| ]+\|", t, re.M)),
    "formula": lambda t: bool(re.search(r"\$[^$]+\$", t)),
    "plain": lambda t: not re.search(r"^(#|\||\d+\. )", t, re.M) and len(t) < 420,
}


failed_calls: ContextVar[list] = ContextVar("failed_calls")


class Watched(ProposalWriter):
    """A call that did not work ends in silence: it must not count as a wise one."""

    async def call_json(self, *args, **kwargs) -> dict:
        try:
            return await super().call_json(*args, **kwargs)
        except Exception as error:
            failed_calls.get().append(type(error).__name__)
            raise


async def run(case: Nuance, plan: PlanWriter, cards: ProactiveWriter, ideas: IdeaWriter) -> tuple[list[str], str]:
    """The problems found (none: passed) and what Cadence would have shown."""
    chat = list(case.chat)
    if case.path == "look":
        speaker = MEMBERS[MATTEO]
        args = {"said": case.text, "photos": ["IMG_2041.jpg"], "earlier": case.earlier, "after_cadence": case.after_cadence}
        look = await plan.asks_to_look(look_request(args, sender=speaker, members=list(MEMBERS.values()), chat=chat))
        return ([] if look is (case.want == "yes") else [f"look={look}"]), f"look={look}"
    if case.path == "ambient":
        shown = []
        for strategy in case.fires:
            if strategy == CS9:
                idea = await ideas.draft(chat=chat_lines(chat), state=STATE, today=TODAY)
                if idea is not None:
                    shown.append(f"[{strategy}] {idea}")
                continue
            draft = await cards.draft(
                strategy, chat=chat_lines(chat), members=MEMBERS, profiles=STATE.members, tasks=STATE.tasks,
                silenced_topics=[], today=TODAY, decisions=STATE.decisions,
            )
            if draft is not None:
                shown.append(f"[{strategy}] {draft.rationale} {draft.payload.model_dump(exclude={'context'})}")
        spoke = bool(shown)
        return ([] if spoke is (case.want == "speak") else ["spoke" if spoke else "stayed silent"]), "\n".join(shown) or "(silent)"
    maybe = case.path == "maybe"
    answer = await plan.answer_question(
        case.text, members=MEMBERS, state=STATE, documents=DOCUMENTS, chat=chat, today=TODAY, maybe=maybe, asker=MATTEO, focus=None
    )
    if answer is None:
        return ["call failed"], "(no answer)"
    problems, text = [], answer.answer
    if bool(text) is not (case.want == "speak"):
        problems.append("spoke" if text else "stayed silent")
    if text and case.must and not re.search(case.must, text, re.IGNORECASE):
        problems.append(f"misses /{case.must}/")
    if text and case.shape and not SHAPES[case.shape](text):
        problems.append(f"not shaped as {case.shape}")
    return problems, ask_text(answer, MEMBERS) or "(silent)"


async def main(split: str, out: str, only: str = "") -> int:
    model = os.environ.get("MUCA_COORDINATOR_MODEL", "gpt-6.2-sol")
    spent = [0.0]

    def count(_who, name, tokens) -> None:
        fresh, cached, _, _, output, _ = tokens
        price = PRICE.get(name, PRICE["gpt-6.2-sol"])
        spent[0] += (fresh * price[0] + cached * price[1] + output * price[2]) / 1e6

    writer = Watched(build_openai_client(os.environ), model=model, record_cost=count)
    plan, cards, ideas = PlanWriter(writer), ProactiveWriter(writer), IdeaWriter(writer)
    slots, rows = asyncio.Semaphore(AT_ONCE), []

    async def one(case: Nuance) -> None:
        async with slots:
            started = time.monotonic()
            for wait in (15, 30, 0):  # the quota is per minute, shared with the live site
                failures: list = []
                failed_calls.set(failures)
                problems, shown = await run(case, plan, cards, ideas)
                if not failures or not wait:
                    break
                await asyncio.sleep(wait)
            if failures:
                problems = [*problems, f"not measured: {failures[0]}"]
        rows.append({
            "name": case.name, "split": case.split, "kind": case.kind, "path": case.path, "want": case.want,
            "passed": not problems, "problems": problems, "shown": shown, "seconds": round(time.monotonic() - started, 1),
        })

    await asyncio.gather(*(one(c) for c in CASES if c.split == split and only in c.name))
    with open(out, "a", encoding="utf-8") as file:
        for row in rows:
            file.write(json.dumps(row, ensure_ascii=False) + "\n")
    by_path: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        by_path[f"{row['path']}, should {row['want']}"].append(row)
        if not row["passed"]:
            print(f"FAIL {row['name']} ({row['kind']}): {', '.join(row['problems'])}\n     {row['shown'][:600]}")
    print()
    for path, found in sorted(by_path.items()):
        print(f"{path:24} {sum(r['passed'] for r in found)}/{len(found)}")
    print(f"total {sum(r['passed'] for r in rows)}/{len(rows)}  about ${spent[0]:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "")))
