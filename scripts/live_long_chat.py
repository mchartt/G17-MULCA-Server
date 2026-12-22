"""
LIVE: whole conversations through the real bridge and its rules (R1-R13), with
the real writer. Spends Azure credit (about 0.3 $ a chat at most).

    AZURE_OPENAI_ENDPOINT=... AZURE_OPENAI_API_KEY=... python scripts/live_long_chat.py out.jsonl [name]

The judge is replaced by the worst one possible: at EVERY message it fires every
strategy, one after the other, until one is posted. What gets through is what
the writer and the rules alone let through; with the real judge it can only be
less. "*" marks a line after which a message from Cadence is welcome (written
before running); anything posted elsewhere counts as unwanted. A message is
15 seconds after the one before it, except after "~": there nobody writes for
two minutes, and Cadence may use the pause (R14).
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from live_conversation_corpus import MEMBERS, STATE, TODAY

from muca_server.agents.openai.client_config import build_openai_client
from muca_server.cognition.coordination.idea import IdeaWriter
from muca_server.cognition.coordination.proactive import ProactiveBridge
from muca_server.cognition.coordination.proactive_writer import ProactiveWriter
from muca_server.cognition.coordination.proposals import ProposalService
from muca_server.cognition.coordination.quiet import quiet_request
from muca_server.cognition.coordination.store import CoordinationStore
from muca_server.cognition.coordination.writer import ProposalWriter
from muca_server.cognition.ports import Utterance

STRATEGIES = ("cs7_blockers_dependencies", "cs3_close_decision", "cs5_owner_and_date", "cs2_delegate_simple_task", "cs9_offer_idea")
WELCOME_LINES = 3  # a card may come up to this many lines after the mark
STEP, SILENCE = 15, 120

CHATS = {
    "ordinary-evening": """
G: ciao a tutti, com'è andata oggi?
B: bene dai, ho sistemato il login
M: io ho avuto lezione fino alle 6, sono cotto
T: idem
G: ho aggiornato le schermate, le trovate su figma
B: viste, belle! il menu mi piace molto di più
G: grazie :)
M: domani mattina finisco il capitolo 3
B: ok io intanto vado avanti con le api delle decisioni
T: per il sondaggio siamo a 34 risposte
G: wow non male
M: quanti ne volevamo?
T: 30, quindi ci siamo
M: perfetto
B: ma avete visto che il prof ha spostato la lezione di giovedì?
G: sì, alle 14
T: comodo, così dormo~
B: ahah
M: allora giovedì dopo lezione ci vediamo in aula studio?
G: per me ok
B: anche per me
T: ci sono
M: ottimo, a giovedì
G: notte!
""",
    "work-with-needs": """
M: riguardavo il piano, siamo messi benino
B: sì, le api sono a metà
M: i test di integrazione però non li ha presi nessuno*
G: vero, e scadono il 2~
B: io fino al 28 sono sulle api
T: vabbè ne riparliamo
G: comunque il mockup è quasi finito
M: top
T: ho dei problemi con i dati, metà delle righe sono vuote
B: export sbagliato? prova in csv
T: ah sì era quello, risolto
G: 👏~
M: per la presentazione usiamo le slide o una demo dal vivo?
G: slide, più sicure
B: demo dal vivo, fa più effetto
M: le slide sono noiose però, e se la demo si rompe siamo fritti*
G: eh appunto
B: decidiamo
M: mah~
T: io torno al sondaggio
G: ok io alle schermate
B: a dopo
""",
    "stuck-then-quiet": """
G: dobbiamo trovare gente per i test di usabilità
T: quanti?
G: cinque almeno
M: chiediamo in classe?
G: già fatto, zero risposte
T: sui social?
G: provato anche lì, niente. non so più cosa inventarmi*
T: neanche io~
M: boh
B: arrivo ora, che succede?
G: niente, non troviamo tester
B: ah
M: cadence per favore non intervenire per un po', ne parliamo tra noi
G: allora, ripartiamo
T: non ho proprio idee
B: io nemmeno, siamo bloccati~
M: e il design document chi lo scrive poi?
B: nessuno per ora
G: live o registrata la demo?
T: boh
M: ok pausa, ci sentiamo dopo
G: ciao
""",
    "english-banter": """
B: morning, who broke the build
T: not me I swear
B: it was me. fixed
G: hahaha
T: legend
M: did anyone read the feedback from the tutor?
G: yes, she liked the mockup and wants more tests~
M: nice
B: more tests, of course
G: I'll run two more on Friday
M: great, thanks Giulia
T: I'm so bad at charts, mine looks like a pizza
B: serve it with fries
T: lol
G: use bars, trust me
T: yeah bars it is
M: should we use tabs or spaces
B: don't start
G: spaces
B: ok we're done here
M: lunch?
T: lunch.
B: five minutes
""",
}
WHO = {"M": 1, "T": 2, "B": 3, "G": 4}


async def play(name: str, writer: ProposalWriter) -> dict:
    now = [time.time()]
    posts: list[tuple[int, str]] = []
    line_no = [0]
    with tempfile.TemporaryDirectory() as folder:
        store = CoordinationStore(Path(folder) / "chat.db")

        async def state():
            return STATE

        store.load_state = state  # the plan of live_conversation_corpus.py

        async def card(proposal) -> None:
            data = {key: value for key, value in proposal.payload.items() if key != "context"}
            posts.append((line_no[0], f"[{proposal.kind.value}] {proposal.rationale} {json.dumps(data, ensure_ascii=False, default=str)}"))

        async def say(text: str) -> None:
            posts.append((line_no[0], f"[idea] {text}"))

        bridge = ProactiveBridge(
            SimpleNamespace(conversation_id="web:SIM", is_private=False, is_ephemeral=False, participants=lambda: MEMBERS),
            writer=ProactiveWriter(writer), store=lambda: store,
            service=lambda: ProposalService(store, clock=lambda: now[0]),
            send_proposal=card, members=lambda: MEMBERS, today=lambda: TODAY, clock=lambda: now[0], ideas=IdeaWriter(writer), say=say,
        )
        pausing, moves_on = asyncio.Event(), asyncio.Event()
        silence = [False]

        async def pause() -> bool:
            """R14 in the time of this script: over at once in a silence, else at the next line."""
            if bridge._lines:
                return False
            if silence[0]:
                return True
            pausing.set()
            try:
                await moves_on.wait()
            finally:  # also when a more urgent card replaces this draft (R2)
                pausing.clear()
            moves_on.clear()
            return not bridge._lines

        async def settle() -> None:
            """Until the draft ended or waits for people."""
            while bridge._task is not None and not bridge._task.done() and not pausing.is_set():
                await asyncio.sleep(0.02)

        bridge._pause = pause
        history, welcome, tried = [], [], 0
        lines = [line for line in CHATS[name].strip().splitlines() if line.strip()]
        for n, line in enumerate(lines, start=1):
            who, text = line.split(": ", 1)
            line_no[0] = n
            now[0] += STEP + (SILENCE if silence[0] else 0)
            silence[0] = False
            quiet_after, text = text.endswith("~"), text.removesuffix("~")
            if text.endswith("*"):
                welcome.append(n)
                text = text[:-1]
            silence[0] = quiet_after
            bridge.heard(WHO[who], MEMBERS[WHO[who]], text, int(now[0] * 1000))
            if pausing.is_set():
                pausing.clear()
                moves_on.set()
                await settle()
            history.append(Utterance(speaker_id=WHO[who], speaker_name=MEMBERS[WHO[who]], content=text, timestamp_ms=int(now[0] * 1000)))
            if "cadence" in text.lower() and (quiet := quiet_request(text)) is not None:
                await bridge.set_quiet(quiet)
            before = len(posts)
            for strategy in STRATEGIES:
                marked = bridge._last_count
                verdict = await bridge.offer(strategy, history=history, message_count=n, assistant_id=0)
                tried += verdict.name == "TAKEN"
                await settle()
                if bridge._last_count != marked and len(posts) == before:
                    raise RuntimeError("a message was posted and not recorded")
                if len(posts) > before or pausing.is_set():
                    break
    wanted = [(n, text) for n, text in posts if any(w <= n <= w + WELCOME_LINES for w in welcome)]
    return {
        "chat": name, "lines": len(lines), "drafts_tried": tried, "welcome": welcome,
        "posted": [{"line": n, "wanted": (n, text) in wanted, "text": text} for n, text in posts],
    }


async def main(out: str, only: str = "") -> int:
    model = os.environ.get("MUCA_COORDINATOR_MODEL", "gpt-6.2-sol")
    failures = [0]

    class Watched(ProposalWriter):
        async def call_json(self, *args, **kwargs) -> dict:
            for wait in (10, 25, 0):
                try:
                    return await super().call_json(*args, **kwargs)
                except Exception:  # the quota is per minute: a refused call must not pass for silence
                    if not wait:
                        failures[0] += 1
                        raise
                    await asyncio.sleep(wait)
            raise AssertionError

    writer = Watched(build_openai_client(os.environ), model=model)
    results = await asyncio.gather(*(play(name, writer) for name in CHATS if only in name))
    with open(out, "a", encoding="utf-8") as file:
        for r in results:
            file.write(json.dumps(r, ensure_ascii=False) + "\n")
            print(f"\n{r['chat']}: {r['lines']} lines, {r['drafts_tried']} drafts tried, welcome after {r['welcome'] or 'none'}")
            for post in r["posted"]:
                print(f"  {'ok      ' if post['wanted'] else 'UNWANTED'} line {post['line']}: {post['text'][:420]}")
    unwanted = sum(not p["wanted"] for r in results for p in r["posted"])
    print(f"\nunwanted {unwanted} in {sum(r['lines'] for r in results)} lines; calls not measured: {failures[0]}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "")))
