"""
PlanCommands: the M4 commands of one group session, used by router.py.

    planning  args.text = the tasks the members wrote, one per line; or
              args.items = [{title, owner_id?, due_date?}] (a list with the
              owners the members already chose)
              -> PlanWriter suggests owners and dates for the tasks without
              an owner -> one "plan" card. All owners chosen: no model call.
    checkin   no args -> checkin.findings() in code; if nothing is late or at
              risk, a notice "on track"; else PlanWriter proposes up to three
              fixes -> one "checkin" card (findings + options)
    task      args.task = task id or its number in the plan, with any of
              args.status, args.owner, args.due, args.title, args.remove;
              or args.add = the title of a new task (+ owner, due)
              -> a member edits the plan by hand (their own action: no card, no model)
    milestone args.add = title (+ due); or args.milestone = its id with
              args.title, args.due or args.remove -> by hand, like task
    why       args.question -> PlanWriter answers from the decision log only,
              with the decisions it rests on as the source
    ask       args.question -> PlanWriter answers from the saved tasks,
              milestones and decisions, each named as the source; when none
              of them answers, the server says so (spec: "@coordinator").
              When the answer needs a fact from outside the project, Cadence
              looks it up on the web by itself (web_research.py), if the server
              has web research on
              With args.files (files shared in the chat, attached_files.py):
              they are read against the plan, kept as documents, and what they
              change becomes cards

After tasks are added (by hand, or a confirmed plan card) the coordinator looks
for a likely dependency in the background (`suggest_dependencies`): a CS7
"possible" card per pair, at most two, which the group confirms or not.

The check-in also runs on time (spec FR15): checkin_timer.py calls
`timed_checkin`, which posts a card only when something is late or at risk.

planning, checkin, why and ask call the model, so they run in the background (like
the kickoff) and only one runs at a time per group: the session reads its
messages one by one and must never wait for the model.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
import logging
import re
import time
from collections.abc import Awaitable, Callable
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any

from .checkin import findings, in_italian, owners_report

from .models import (
    MemberProfile,
    MAX_TEXT,
    MAX_TITLE,
    BlockerCertainty,
    BlockerPayload,
    Decision,
    Evidence,
    PlanItem,
    PlanPayload,
    ProactiveContext,
    ProposalKind,
    TaskAssignmentPayload,
    TaskStatus,
)
from .plan_writes import topic_key
from .ask_action import AskAction
from .ask_cards import DEPENDENCY_STRATEGY, action_draft, card_line
from .attached_files import AttachedFile, attached_files, file_notes, with_read_text
from .photo_request import look_request
from .plan_writer import AskAnswer, PlanWriter, ResearchRequest, WhyAnswer
from .proposals import ProposalService, new_id
from .quiet import quiet_reply, quiet_request
from .writer import MAX_RATIONALE_CHARS, check_rationale
from .web_research import WebResearcher, asks_to_search_again, is_italian, research_text
from .wording import italian, localize, sources_label, written_in_italian
from .store import CoordinationStore, DependencyError

logger = logging.getLogger(__name__)

# The strategy a dependency card belongs to: "Not now" on one silences the
# same strategy and topic (the task's title) as a CS7 card from the chat.
MAX_DEPENDENCY_CARDS = 2

BUSY = "The coordinator is already working on a request for this group: its answer will appear here."
# How long the task a member was last talking about stays "it" for Cadence.
FOCUS_SECONDS = 30 * 60
MAX_TASKS_TEXT = 4000
MAX_QUESTION = 500
MAX_GLIMPSED = 5
GLIMPSED = (
    "(what is written in a picture a member passed on in the chat. It is not part of the project and gives no "
    "work to anybody: use it only to answer about the picture itself)"
)
MAX_RESEARCHES = 2  # at once per group: the others wait their turn
NOT_SAVED = (
    "Nothing saved answers this. I can only read the plan, the milestones and the decisions the group confirmed."
)


class PlanCommands:
    def __init__(
        self,
        *,
        participants: Callable[[], dict[int, str]],
        store: Callable[[], CoordinationStore],
        service: Callable[[], ProposalService],
        writer: PlanWriter,
        send_proposal: Callable[[Any], Awaitable[None]],
        notice: Callable[[bool, str, str], Awaitable[None]],
        send_state: Callable[[str], Awaitable[None]],
        unavailable: Callable[[str, str], Awaitable[None]],
        today: Callable[[], date] = date.today,
        recent_chat: Callable[[], Awaitable[list[str]]] | None = None,
        remember: Callable[[int, str, str], Awaitable[None]] | None = None,
        answered: Callable[[str], Awaitable[None]] | None = None,
        silent: Callable[[str], Awaitable[None]] | None = None,
        keep_document: Callable[[str, str, int, str], Awaitable[str]] | None = None,
        charter_from: Callable[[int, str, str], Awaitable[bool]] | None = None,
        clock: Callable[[], float] = time.monotonic,
        researcher: WebResearcher | None = None,
        activity: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> None:
        self._participants = participants
        self._store = store
        self._service = service
        self._writer = writer
        self._send_proposal = send_proposal
        self._notice = notice
        self._send_state = send_state
        self._unavailable = unavailable
        self._today = today
        # The last lines of the chat (Cadence's own included), and where a
        # question and its answer are written so the next turn sees them.
        self._recent_chat = recent_chat
        self._remember = remember
        self._answered = answered
        self._silent = silent
        # Files shared in the chat: keep one as a document ("" or why not), and
        # draft the charter card from one that is the project's assignment.
        self._keep_document = keep_document
        self._charter_from = charter_from
        # What was written in the last pictures that did not become documents (a
        # joke, a meme): only here, so "what does it say?" can be answered.
        self._glimpsed: dict[str, str] = {}
        self._task: asyncio.Task | None = None
        self._dependencies: asyncio.Task | None = None
        self._owners: asyncio.Task | None = None
        # Messages to Cadence ("ask") wait their turn instead of being refused:
        # on 20/11 a second message while the first was being answered got
        # "already working" and, for a follow-up, nothing at all. One at a
        # time per group (asyncio.Lock wakes waiters in arrival order), so two
        # answers never read or draft cards from a half-updated plan.
        self._ask_lock = asyncio.Lock()
        self._asks: set[asyncio.Task] = set()
        # Web research: the loop, and the "searching the web" line of the clients.
        self._researcher = researcher
        self._activity = activity
        self._research_slots = asyncio.Semaphore(MAX_RESEARCHES)
        # The task each member was last talking about with Cadence, by task id
        # (never a title): "sono al 30%" after "Frontend Application" needs no
        # new question. Per member, in this session only, for FOCUS_SECONDS.
        self._clock = clock
        self._focus: dict[int, tuple[str, float]] = {}

    @property
    def busy(self) -> bool:
        """A member's request (planning, check-in, ask...) is running or waiting its turn."""
        return (self._task is not None and not self._task.done()) or bool(self._asks)

    async def handle(self, message) -> None:
        """Entry point for planning, checkin, task, why and ask (router.py checked membership)."""
        if message.command == "task":
            await self._on_task(message)
            return
        if message.command == "milestone":
            await self._on_milestone(message)
            return
        if message.command == "ask":
            task = asyncio.create_task(self._queued_ask(message))
            self._asks.add(task)
            task.add_done_callback(self._asks.discard)
            return
        handlers = {"planning": self._planning, "checkin": self._checkin, "why": self._why}
        if self._task is not None and not self._task.done():
            said = str(message.args.get("question") or message.args.get("text") or "")
            it = italian(await self._store().setting("language"), said)
            await self._notice(False, localize(BUSY, it), message.request_id)
            return
        self._task = asyncio.create_task(self._run(handlers[message.command], message))

    async def _queued_ask(self, message) -> None:
        async with self._ask_lock:
            await self._run(self._ask, message)

    async def asks_to_look(self, message) -> bool:
        """Command "look": is this member asking Cadence to look at a photo? (photo_request.py)"""
        members = self._participants()
        chat = await self._recent_chat() if self._recent_chat is not None else []
        return await self._writer.asks_to_look(
            look_request(message.args, sender=members.get(message.member_id, "a member"), members=list(members.values()), chat=chat)
        )

    def focus(self, member_id: int) -> str | None:
        """The task id this member was last talking about, if recent."""
        found = self._focus.get(member_id)
        if found is None or self._clock() - found[1] > FOCUS_SECONDS:
            self._focus.pop(member_id, None)
            return None
        return found[0]

    async def wait(self) -> None:
        # Only the unfinished ones: awaiting finished tasks never yields, so the
        # done-callbacks that empty the set would never run (a busy loop).
        while pending := [t for t in self._asks if not t.done()]:
            await asyncio.gather(*pending, return_exceptions=True)
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)
        if self._dependencies is not None:
            await asyncio.gather(self._dependencies, return_exceptions=True)

    def suggest_owners(self, new_ids: list[str], channel: str, *, evidence: list[dict] = ()) -> None:
        """
        A confirmed dependency card can add tasks nobody owns (the task that
        waits, the work it waits on). They stay unassigned, and Cadence asks
        who takes them with the same card as "Find owners" (decided 22/11:
        better a card to assign well than an owner guessed from the chat).
        `evidence`: the messages behind the dependency card, shown under "Why?".
        """
        if not new_ids or (self._owners is not None and not self._owners.done()):
            return
        self._owners = asyncio.create_task(self._owner_cards(set(new_ids), channel, evidence))

    async def _owner_cards(self, new_ids: set[str], channel: str, evidence: list[dict]) -> None:
        try:
            await self._find_owners(
                SimpleNamespace(channel=channel, request_id="", event="coordinator_command"),
                only=new_ids,
                evidence=[Evidence.model_validate(e) for e in evidence],
            )
        except Exception:
            logger.exception("Could not suggest owners for the tasks a dependency card added")

    def suggest_dependencies(self, new_ids: list[str], channel: str) -> None:
        """
        After tasks are added, look for a likely dependency without making the
        member wait: one model call in the background, then a CS7 "possible"
        card per new pair (at most two). One look at a time per group: tasks
        added while one runs are not looked at again (no queue of calls).
        """
        if not new_ids or (self._dependencies is not None and not self._dependencies.done()):
            return
        self._dependencies = asyncio.create_task(self._dependency_cards(list(new_ids), channel))

    async def _dependency_cards(self, new_ids: list[str], channel: str) -> None:
        try:
            store = self._store()
            state = await store.load_state()
            open_tasks = [t for t in state.tasks if t.status != TaskStatus.DONE]
            if len(open_tasks) < 2:
                return
            members = self._participants()
            drafted = await self._writer.draft_dependencies(new_ids, state=state, members=members)
            if not drafted or not drafted[0]:
                return
            links, rationale = drafted
            tasks = {t.task_id: t for t in state.tasks}
            now = self._service().now()
            silenced = {topic for sid, topic in await store.active_snoozes(now) if sid == DEPENDENCY_STRATEGY}
            waiting = {
                topic_key(str(p.payload.get("title", "")))
                for p in await store.open_proposals(now)
                if p.kind is ProposalKind.BLOCKER
            }
            posted = 0
            for link in links:
                task, other = tasks[link.task_id], tasks[link.waits_on]
                if topic_key(task.title) in silenced | waiting or posted >= MAX_DEPENDENCY_CARDS:
                    continue
                payload = BlockerPayload(
                    context=ProactiveContext(
                        strategy_id=DEPENDENCY_STRATEGY,
                        topic=task.title[:120],
                        evidence=[
                            Evidence(speaker="Plan", text=f"New task: {task.title}"[:300]),
                            Evidence(speaker="Plan", text=f"Open task: {other.title}"[:300]),
                        ],
                    ),
                    task_id=task.task_id,
                    title=task.title,
                    depends_on_task_id=other.task_id,
                    question=f"Does “{task.title}” wait on “{other.title}”? {link.reason}"[:300],
                    certainty=BlockerCertainty.POSSIBLE,
                )
                # One reason per card: the model gives one sentence for all the
                # links ("these three tasks…"), which fits none of them (22/11).
                reason = rationale
                if len(links) > 1:
                    reason = (
                        f"Intervengo perché «{task.title}» è appena entrata nel piano e potrebbe aver bisogno prima di «{other.title}»."
                        if italian(state.language, rationale)
                        else f"Stepping in because “{task.title}” was just added and may need “{other.title}” first."
                    )[:MAX_RATIONALE_CHARS]
                proposal = await self._service().create(
                    ProposalKind.BLOCKER, payload, rationale=reason, origin_channel=channel
                )
                await self._send_proposal(proposal)
                waiting.add(topic_key(task.title))
                posted += 1
        except Exception:
            # Project rule: a suggestion that fails never breaks the plan or the chat.
            logger.exception("dependency suggestion failed")

    async def _run(self, handler, message) -> None:
        try:
            await handler(message)
        except Exception:
            await self._unavailable(message.event, message.request_id)

    # ------------------------------------------------------------------

    async def _planning(self, message) -> None:
        if message.args.get("owners") is True:
            await self._find_owners(message)
            return
        members = self._participants()
        chosen: list[PlanItem] = []  # tasks whose owner the members already chose
        text = str(message.args.get("text", "")).strip()[:MAX_TASKS_TEXT]
        items = message.args.get("items")
        if isinstance(items, list) and items:
            open_titles = []
            for raw in items[:15]:
                if not isinstance(raw, dict):
                    continue
                title = " ".join(str(raw.get("title", "")).split())[:MAX_TITLE]
                if not title:
                    continue
                owner = _member_id(raw.get("owner_id"), members)
                due = _date(raw.get("due_date"))
                if owner is _INVALID or due is _INVALID:
                    await self._notice(False, f"Check “{title}”: its owner must be a member and its date a real day.", message.request_id)
                    return
                if due is not None and due < self._today():
                    await self._notice(False, f"The date of “{title}” is in the past.", message.request_id)
                    return
                if owner is None:
                    open_titles.append(title if due is None else f"{title} (by {due.isoformat()})")
                else:
                    chosen.append(PlanItem(title=title, owner_id=owner, reason="Chosen by the group.", due_date=due))
            text = "\n".join(open_titles)
        if not text and not chosen:
            await self._notice(False, "Write the tasks, one per line, then send them.", message.request_id)
            return
        if text:
            state = await self._store().load_state()
            draft = await self._writer.draft_plan(text, members=members, state=state, today=self._today())
            if draft is None:
                await self._unavailable(message.event, message.request_id)
                return
            payload = PlanPayload(items=[*chosen, *draft.payload.items][:15])
            rationale = draft.rationale
        else:  # every owner chosen by the members: nothing to suggest, no model call
            payload = PlanPayload(items=chosen)
            rationale = f"{members.get(message.member_id, 'A member')} listed the tasks with their owners."
        proposal = await self._service().create(
            ProposalKind.PLAN, payload, rationale=rationale, origin_channel=message.channel
        )
        await self._send_proposal(proposal)
        await self._notice(True, "Plan card posted: any member can confirm or reject it.", message.request_id)

    async def _find_owners(self, message, *, only: set[str] | None = None, evidence: list[Evidence] = ()) -> None:
        """
        "Find owners" (Matteo, 20/11): every open task with no owner, and the
        member Cadence suggests for each from the profiles, in one plan card.
        Confirming gives each task that owner (a task someone took meanwhile
        is left alone). Nothing changes before a member confirms.
        """
        members = self._participants()
        state = await self._store().load_state()
        quiet = only is not None  # nobody asked: no notices, only the card
        ownerless = [
            t for t in state.tasks
            if t.owner_id is None and t.status != TaskStatus.DONE and (only is None or t.task_id in only)
        ][:15]
        if not ownerless:
            if not quiet:
                await self._notice(True, "Every open task already has an owner.", message.request_id)
            return
        text = "\n".join(t.title for t in ownerless)
        draft = await self._writer.draft_plan(text, members=members, state=state, today=self._today())
        if draft is None or len(draft.payload.items) != len(ownerless):
            if not quiet:
                await self._unavailable(message.event, message.request_id)
            return
        items = [
            PlanItem(title=task.title, owner_id=item.owner_id, reason=item.reason, due_date=task.due_date, task_id=task.task_id)
            for task, item in zip(ownerless, draft.payload.items)
        ]
        if quiet and evidence and all(item.owner_id is None for item in items):
            # Nobody to suggest: on a plan card "Confirm" would change nothing
            # (21/12 live, "Server access from Matteo: anyone"). A card with
            # "I'll take it" for each task instead.
            await self._who_takes_it(ownerless, list(evidence), message.channel)
            return
        proposal = await self._service().create(
            ProposalKind.PLAN, PlanPayload(items=items), rationale=draft.rationale, origin_channel=message.channel
        )
        await self._send_proposal(proposal)
        if not quiet:
            await self._notice(True, "Cadence suggested owners in a card: any member can confirm it.", message.request_id)

    async def _who_takes_it(self, tasks: list, evidence: list[Evidence], channel: str) -> None:
        """One owner card, with no owner suggested, for each task a dependency just added."""
        it = italian(await self._store().setting("language"), evidence[-1].text)
        for task in tasks:
            payload = TaskAssignmentPayload(
                context=ProactiveContext(strategy_id="cs5_owner_and_date", topic=task.title[:120], evidence=evidence),
                task_id=task.task_id,
                title=task.title,
                due_date=task.due_date,
            )
            rationale = (
                "Questa attività è appena entrata nel piano e non ha ancora un responsabile."
                if it else "This task has just been added to the plan and nobody owns it yet."
            )
            await self._send_proposal(
                await self._service().create(ProposalKind.TASK_OWNER, payload, rationale=rationale, origin_channel=channel)
            )

    async def _checkin(self, message) -> None:
        asker = self._participants().get(message.member_id, "")
        await self.run_checkin(message.channel, message.request_id, quiet=False, asked_by=asker)

    async def run_checkin(self, channel: str, request_id: str, *, quiet: bool, asked_by: str = "") -> bool:
        """
        The check-in, on command or on time. True when a card was posted.
        `quiet` (the timed one): no notice when on track or when the model
        fails, because nobody asked and the chat must not fill with notices.
        `asked_by`: the member who asked for it; the card then says so instead
        of "Stepping in because" (Cadence did not step in: it was asked).
        """
        members = self._participants()
        state = await self._store().load_state()
        found = findings(state, members, self._today())
        report = owners_report(state, members)
        status = ("Open tasks — " + "; ".join(report)) if report else "Nobody has open tasks."
        if not found:
            if not quiet:
                await self._notice(True, f"Check-in: on track, nothing late or at risk. {status}", request_id)
            return False
        draft = await self._writer.draft_checkin(found, members=members, state=state, today=self._today())
        if draft is None:
            if not quiet:
                await self._unavailable("coordinator_command", request_id)
            return False
        it = italian(state.language, draft.rationale)
        payload = draft.payload
        if it:
            payload = payload.model_copy(update={"findings": [in_italian(f) for f in payload.findings]})
        proposal = await self._service().create(
            ProposalKind.CHECKIN,
            payload,
            rationale=asked_rationale(draft.rationale, asked_by, it),
            origin_channel=channel,
        )
        await self._send_proposal(proposal)
        if not quiet:
            await self._notice(True, f"Check-in card posted. {status}", request_id)
        return True

    async def timed_checkin(self) -> bool:
        """Called by checkin_timer.py; skipped while a member's command is running."""
        if (self._task is not None and not self._task.done()) or self._asks:
            return False
        return await self.run_checkin("group", "", quiet=True)

    async def _why(self, message) -> None:
        question = str(message.args.get("question", "")).strip()[:MAX_QUESTION]
        if not question:
            await self._notice(False, "Write the question about the decision.", message.request_id)
            return
        state = await self._store().load_state()
        if not state.decisions:
            await self._notice(True, "No decision has been recorded yet.", message.request_id)
            return
        answer = await self._writer.answer_why(question, decisions=state.decisions)
        if answer is None:
            await self._unavailable(message.event, message.request_id)
            return
        await self._notice(True, why_text(answer, self._participants()), message.request_id)

    def answer_late(
        self, member_id: int, text: str, post: Callable[[str], Awaitable[None]], *, maybe: bool = True
    ) -> bool:
        """
        A member's chat message answered by Cadence in the chat (with `post`),
        not as the reply to a command. False when a request is already running.

        maybe=True (CS6): any time after Cadence asked them about a task's
        progress, read as a possible reply; silence when it is about something else.
        maybe=False (R11): the intervention agent judged the message addressed
        to the assistant; Cadence answers it, the lab's main agent does not.
        """
        if self._task is not None and not self._task.done():
            return False
        message = SimpleNamespace(
            event="coordinator_command", command="ask", member_id=member_id, request_id="",
            channel="group", args={"question": text, **({"maybe": True} if maybe else {})},
        )

        async def quiet() -> None:  # a failure on a message not sent to Cadence is never announced
            try:
                await self._ask(message, post=post)
            except Exception:
                logger.exception("late progress reply failed")

        async def in_turn() -> None:  # after the messages to Cadence already waiting
            async with self._ask_lock:
                await quiet()

        task = asyncio.create_task(in_turn())
        self._asks.add(task)
        task.add_done_callback(self._asks.discard)
        return True

    async def _ask(self, message, post: Callable[[str], Awaitable[None]] | None = None) -> None:
        question = str(message.args.get("question", "")).strip()[:MAX_QUESTION]
        files = attached_files(message.args.get("files"))
        if files:
            await self._ask_about_files(message, question, files)
            return
        if not question:
            await self._notice(False, "Write what you want to ask Cadence.", message.request_id)
            return
        store = self._store()
        state = await store.load_state()
        members = self._participants()
        chat = await self._recent_chat() if self._recent_chat is not None else []
        maybe = message.args.get("maybe") is True  # a follow-up that does not name Cadence
        now = self._service().now()
        pending = [card_line(c, members) for c in await store.open_proposals(now)][:8]
        ledger = await store.progress_checkins()
        answer = await self._writer.answer_question(
            question,
            members=members,
            state=state,
            documents=self._with_glimpsed(await store.document_texts()),
            chat=chat,
            today=self._today(),
            maybe=maybe,
            pending=pending,
            asker=message.member_id,
            focus=self.focus(message.member_id),
            checkins=_checkin_lines(ledger, state, members, now),
        )
        if answer is None and not maybe and (quiet := quiet_request(question)) is not None:
            # R13 is already on (or off): only the words are missing.
            answer = AskAnswer(quiet_reply(quiet, state.language, question), [], [], [])
        if answer is not None:
            # What this answer was about becomes the member's focus: the task its
            # action changes, else the one task it named (a list keeps the old one).
            named = answer.action.task_id if answer.action is not None and answer.action.task_id else None
            if named is None and len(answer.tasks) == 1:
                named = answer.tasks[0].task_id
            if named is not None:
                self._focus[message.member_id] = (named, self._clock())
        if answer is not None and answer.research is not None and self._researcher is not None:
            await self._start_research(answer.research, message, question, state.language, post)
            return
        if answer is None and not maybe:
            if post is None:  # a chat message has no request to fail: silence
                await self._unavailable(message.event, message.request_id)
            return
        if answer is None or not answer.answer:
            # A "maybe" Cadence stays silent on (not meant for it, or the call
            # failed: never "unavailable" for a message not sent to Cadence).
            # The web no longer forwards these to the lab's agent, which
            # answered them a second time (20/11 test space), so the line is
            # kept here: the chat's memory still has the whole conversation.
            if self._remember is not None and post is None:  # a late reply is already in the log
                await self._remember(message.member_id, question, "")
            if post is None:
                await self._notice(True, "", message.request_id)
            if self._silent is not None:
                # Not for Cadence after all: the message may still deserve a card.
                await self._silent(question)
            return
        await self._note_progress(answer, state, now)
        # The sources line is in the answer's own language (it can differ from the setting).
        text = ask_text(answer, members, it=written_in_italian(answer.answer))
        if answer.progress is not None and answer.progress[1] in ("on_track", "declined") and answer.action is None:
            # A short "grazie" or "ok" to a progress reply needs no sources line.
            text = answer.answer
        card = None
        if answer.action is not None and answer.action.kind == "profile":
            await self._save_profile(message.member_id, answer.action, members)
            answer = replace(answer, action=None)  # saved: it is not a card
        if answer.action is not None:
            # The member asked for a change: it becomes a card a member confirms,
            # never a change made here. The server's own checks have the last word.
            card, refusal = await self._action_card(answer.action, message, question, chat, state, answer.answer)
            if refusal:
                text = refusal
        if self._remember is not None:
            # The question and the answer join the chat's memory: the next
            # message, a follow-up or a catch-up sees them.
            # A late reply's own words are already in the log (they came as user_text).
            said = "" if post is not None else question
            await self._remember(message.member_id, said, text.split("\n")[0] if card is None and answer.action else answer.answer)
        if card is not None:
            await self._send_proposal(card)
        elif message.args.get("maybe") and self._silent is not None:
            # Answered in words, with no card of its own: the judge's card for
            # this message (held by R10) is offered too. Group test 23/11:
            # "per il RASD mi servono prima i wireframe di Marco", written right
            # after its author talked to Cadence, got the answer "the link is
            # not recorded yet" and no card to record it. The card's own checks
            # (R3, R4, R9...) still apply.
            await self._silent(question)
        if post is None and self._answered is not None:
            # The channel posts this answer itself (it comes back as a notice):
            # the router is told, so the web space can show it too.
            await self._answered(text)
        if post is not None:
            await post(text)
            return
        # Last, so this request is over when the member reads the answer: a
        # follow-up typed at once is never refused as "already working" (20/11 e2e).
        await self._notice(True, text, message.request_id)

    async def _start_research(
        self, wanted: ResearchRequest, message, question: str, group_language: str, post: Callable[[str], Awaitable[None]] | None
    ) -> None:
        """
        The answer is on the web. The search takes seconds, so it runs on its
        own: this request's turn ends here, and the next message to Cadence is
        answered meanwhile. Nothing in it can change the plan: the result is
        a chat message.
        """
        if group_language in ("it", "en"):
            wanted = replace(wanted, language="Italian" if group_language == "it" else "English")
        if self._remember is not None and post is None:  # a late reply is already in the log
            await self._remember(message.member_id, question, "")
        task = asyncio.create_task(self._look_up(wanted, message, post))
        self._asks.add(task)
        task.add_done_callback(self._asks.discard)

    async def _look_up(self, wanted: ResearchRequest, message, post: Callable[[str], Awaitable[None]] | None) -> None:
        it = is_italian(wanted.language)
        try:
            if wanted.refused:
                text = memory = (
                    "Non cerco questa domanda sul web: conterrebbe dati privati del gruppo. Riscrivila senza nomi, contatti o testi del progetto."
                    if it
                    else "I won't search the web for this: the question would carry private data of the group. Ask it again without names, contacts or project texts."
                )
            else:
                again = asks_to_search_again(str(message.args.get("question") or ""))
                found = None if again else await self._researcher.recall(wanted.question, language=wanted.language)
                if found is None:
                    async with self._research_slots:
                        await self._show("searching", message.request_id)
                        try:
                            found = await self._researcher.run(
                                wanted.question, complex_=wanted.complex_, today=self._today(), language=wanted.language
                            )
                        finally:
                            await self._show("idle", message.request_id)
                text = research_text(found, it=it)
                memory = found.text or text  # the chat's memory keeps the answer with its marks, not the links
            if self._remember is not None:
                await self._remember(message.member_id, "", memory)
            if post is not None:
                await post(text)
                return
            if self._answered is not None:
                await self._answered(text)
            await self._notice(True, text, message.request_id)
        except Exception:
            logger.exception("web research answer failed")
            if post is None:
                await self._unavailable(message.event, message.request_id)

    async def _show(self, state: str, request_id: str) -> None:
        if self._activity is not None:
            await self._activity(state, request_id)

    async def _ask_about_files(self, message, question: str, files: list[AttachedFile]) -> None:
        """
        A message with files (attached_files.py): Cadence reads them against
        the plan, answers, keeps the ones about the project as documents, and
        proposes each change they call for as a card. Shared without calling
        Cadence (args.unasked), a file that has nothing to do with the project
        gets no answer and is not kept.
        """
        store, members, now = self._store(), self._participants(), self._service().now()
        state = await store.load_state()
        chat = await self._recent_chat() if self._recent_chat is not None else []
        said = "\n".join([question, *(f"📎 {f.name}" for f in files)]).strip()
        readable = [f for f in files if f.seen]
        it = italian(state.language, question or " ".join(line.split(": ", 1)[-1] for line in chat[-10:]))
        if not readable and not question:
            await self._finish_files(message, said, file_notes(files, refused="", it=it))
            return
        answer = await self._writer.answer_question(
            question,
            members=members,
            state=state,
            documents=await store.document_texts(),
            chat=chat,
            today=self._today(),
            pending=[card_line(c, members) for c in await store.open_proposals(now)][:8],
            asker=message.member_id,
            focus=self.focus(message.member_id),
            checkins=_checkin_lines(await store.progress_checkins(), state, members, now),
            files=files,
        )
        if answer is not None and not answer.relevant and message.args.get("unasked") is True:
            await self._finish_files(message, said, "")
            return
        if answer is not None:
            it = written_in_italian(answer.answer)
            await self._note_progress(answer, state, now)
            readable = with_read_text(readable, answer.pictures or {})
            if not answer.relevant:
                self._glimpse(readable)
        refused = ""
        if self._keep_document is not None and (answer is None or answer.relevant):
            for f in readable:
                if not f.text:  # a picture with nothing to keep, or not read this time
                    continue
                problem = await self._keep_document(f.name, f.text, message.member_id, f.file)
                refused = problem or refused
        notes = file_notes(files, refused=localize(refused, it), it=it)
        if answer is None:
            failed = "Ora non riesco ad analizzarlo: richiedimelo tra poco." if it else "I can't go through it right now: ask me again in a moment."
            await self._finish_files(message, said, f"{failed} {notes}".strip())
            return
        cards, refusals = [], []
        names = ", ".join(f"«{f.name}»" if it else f"“{f.name}”" for f in readable)
        asker = members.get(message.member_id, "")
        rationale = (f"Da {names}, {'condiviso' if len(readable) == 1 else 'condivisi'} da {asker} in chat." if it else f"From {names}, shared by {asker} in the chat.")
        for action in (answer.action, *answer.more):
            if action is None:
                continue
            # Checked against the cards just made too, so two never ask the same thing.
            card, refusal = await self._action_card(
                action, message, said, chat, state, answer.answer, rationale=rationale[:MAX_RATIONALE_CHARS]
            )
            if card is not None:
                cards.append(card)
                await self._send_proposal(card)
            elif refusal:
                refusals.append(refusal)
        charter = False
        if answer.assignment and state.charter is None and self._charter_from is not None:
            brief = "\n\n".join(f.text for f in readable if f.text)
            charter = bool(brief) and await self._charter_from(message.member_id, brief, message.channel)
        words = [answer.answer, *([] if cards else dict.fromkeys(refusals))]
        if charter:
            words.append(
                "Ho preparato anche la card con obiettivo, consegne e scadenze del progetto, da confermare." if it
                else "I also prepared the card with the project's goal, deliverables and dates, to confirm."
            )
        if notes:
            words.append(notes)
        # The attached files are the ones just shared: not named again as sources.
        attached = {f.name for f in files}
        shown = replace(answer, answer="\n\n".join(words), documents=[d for d in answer.documents if d not in attached])
        await self._finish_files(message, said, ask_text(shown, members, it=it), remembered=answer.answer)

    def _glimpse(self, files: list[AttachedFile]) -> None:
        for f in files:
            if f.pictures and f.text:
                self._glimpsed.pop(f.name, None)
                self._glimpsed[f.name] = f.text
        self._glimpsed = dict(list(self._glimpsed.items())[-MAX_GLIMPSED:])

    def _with_glimpsed(self, documents: list[tuple[str, str]]) -> list[tuple[str, str]]:
        known = {name for name, _ in documents}
        return [*documents, *((name, f"{GLIMPSED}\n{text}") for name, text in self._glimpsed.items() if name not in known)]

    async def _note_progress(self, answer: AskAnswer, state, now: float) -> None:
        """
        CS6: what the member said about a task's progress, kept so the
        coordinator does not ask again (memory, not a change of the plan).
        """
        if answer.progress is None:
            return
        task = next(t for t in state.tasks if t.task_id == answer.progress[0])
        due = task.due_date.isoformat() if task.due_date else ""
        await self._store().record_progress(task.task_id, due, answer.progress[1], now)

    async def _finish_files(self, message, said: str, text: str, *, remembered: str | None = None) -> None:
        """The end of a message with files: the chat's memory, the other channels, then the answer."""
        if self._remember is not None:
            await self._remember(message.member_id, said, remembered if remembered is not None else text)
        if text and self._answered is not None:
            await self._answered(text)
        await self._notice(True, text, message.request_id)

    async def _save_profile(self, member_id: int, action: AskAction, members: dict[int, str]) -> None:
        """
        What a member said about themselves, kept as their profile (22/11: a
        member who joins from Discord or Slack is asked what the web app asks
        at the door). Their own words about themselves, so no card; what they
        did not say keeps its earlier value.
        """
        store = self._store()
        old = next((m for m in (await store.load_state()).members if m.member_id == member_id), None)
        await store.upsert_member(
            MemberProfile(
                member_id=member_id,
                display_name=(old.display_name if old else "") or members.get(member_id, "member"),
                discipline=action.discipline or (old.discipline if old else ""),
                skills=list(action.skills) or (old.skills if old else []),
                weekly_hours=action.weekly_hours if action.weekly_hours is not None else (old.weekly_hours if old else None),
                background=old.background if old else "",
            )
        )
        await self._send_state("")

    async def _action_card(
        self, action: AskAction, message, question: str, chat: list[str], state, said: str, *, rationale: str = ""
    ):
        """
        A change asked of Cadence in words, as a pending card (ask_cards.py
        decides which, or what to say instead). Returns (card, "") or
        (None, the sentence for the member). Never a change by itself.
        """
        members = self._participants()
        asker = members.get(message.member_id, "A member")
        evidence = [Evidence(speaker=line.split(": ", 1)[0][:80], text=line.split(": ", 1)[1][:300])
                    for line in chat[-2:] if ": " in line and line.split(": ", 1)[1].strip()]
        evidence = (evidence + [Evidence(speaker=asker, text=question[:300])])[-5:]
        draft = action_draft(
            action,
            state=state,
            open_cards=await self._store().open_proposals(self._service().now()),
            members=members,
            evidence=evidence,
            # The answer is in the member's language: a short question ("50% prototipo") says less.
            it=italian(state.language, f"{question} {said}"),
        )
        if isinstance(draft, str):
            return None, draft
        kind, payload = draft
        # The card's reason says who asked: Cadence's own answer is already the
        # chat message right below, and the same sentence twice read as an echo
        # (live test 20/11).
        it = italian(state.language, f"{question} {said}")
        rationale = rationale or (f"Richiesta di {asker} in chat." if it else f"Asked by {asker} in the chat.")
        card = await self._service().create(kind, payload, rationale=rationale, origin_channel=message.channel)
        return card, ""

    async def _on_task(self, message) -> None:
        """
        A member edits the plan by hand: a new task, or the status, owner,
        date or title of one, or its removal. Their own action: no card, no
        model. Every value is checked here (the owner is a member, the date
        is a real day), exactly as for a card.
        """
        args = message.args
        members = self._participants()
        fields: dict = {}
        if "status" in args:
            status = str(args.get("status", "")).strip().lower()
            if status not in {s.value for s in TaskStatus}:
                await self._notice(False, "Status must be todo, doing, done or blocked.", message.request_id)
                return
            fields["status"] = status
        if "owner" in args:
            owner = _member_id(args.get("owner"), members)
            if owner is _INVALID:
                await self._notice(False, "The owner must be a member of this group.", message.request_id)
                return
            fields["owner_id"] = owner
        if "due" in args:
            due = _date(args.get("due"))
            if due is _INVALID:
                await self._notice(False, "Write the date as YYYY-MM-DD.", message.request_id)
                return
            fields["due_date"] = due.isoformat() if due else None
        if "title" in args or "add" in args:
            title = " ".join(str(args.get("add") or args.get("title") or "").split())
            if not title or len(title) > MAX_TITLE:
                await self._notice(False, f"Write the task in a few words (up to {MAX_TITLE} characters).", message.request_id)
                return
            fields["title"] = title
        if "progress" in args:
            try:
                progress = int(args.get("progress"))
            except (TypeError, ValueError):
                progress = -1
            if not 0 <= progress <= 100:
                await self._notice(False, "Progress is a number from 0 to 100.", message.request_id)
                return
            fields["progress"] = progress
        if "description" in args:
            description = str(args.get("description") or "").strip()
            if len(description) > MAX_TEXT:
                await self._notice(False, f"Keep the description under {MAX_TEXT} characters.", message.request_id)
                return
            fields["description"] = description

        tasks = (await self._store().load_state()).tasks
        by_hand = f"by hand ({members.get(message.member_id, 'a member')})"
        depends_on: list[str] | None = None
        if "depends_on" in args:
            depends_on = _task_ids(args.get("depends_on"), tasks)
            if depends_on is None:
                await self._notice(False, "Choose the tasks it waits on from the ones in this plan.", message.request_id)
                return

        if "add" in args:
            try:
                await self._store().add_task_by_hand(
                    new_id(), fields["title"], fields.get("owner_id"), fields.get("due_date"), fields.get("description", ""), depends_on, by_hand
                )
            except DependencyError as error:
                await self._notice(False, _dependency_refusal(error), message.request_id)
                return
            owner_name = members.get(fields.get("owner_id"), "nobody yet")
            await self._notice(True, f"Task added: “{fields['title']}” ({owner_name}).", message.request_id)
            await self._send_state("")
            if not depends_on:  # the member already said what it waits on: nothing to suggest
                added = next(
                    (t.task_id for t in (await self._store().load_state()).tasks if t.task_id not in {x.task_id for x in tasks}),
                    None,
                )
                if added:
                    self.suggest_dependencies([added], message.channel)
            return

        ref = str(args.get("task", "")).strip()
        task = next((t for t in tasks if t.task_id == ref), None)
        if task is None and ref.isdigit() and 1 <= int(ref) <= len(tasks):
            task = tasks[int(ref) - 1]  # the number shown in the plan
        if task is None:
            await self._notice(False, "No such task in the plan.", message.request_id)
            return
        if args.get("remove") is True:
            await self._store().remove_task(task.task_id)
            await self._notice(True, f"“{task.title}” was removed from the plan.", message.request_id)
            await self._send_state("")
            return
        if not fields and depends_on is None:
            await self._notice(False, "Say what to change: status, owner, date, title, description, progress or what it waits on.", message.request_id)
            return
        try:
            await self._store().edit_task(task.task_id, fields, depends_on, by_hand)
        except DependencyError as error:
            await self._notice(False, _dependency_refusal(error), message.request_id)
            return
        changes = []
        if "status" in fields:
            changes.append(f"is now {fields['status']}")
        if "owner_id" in fields:
            changes.append(f"is {members[fields['owner_id']]}'s" if fields["owner_id"] is not None else "has no owner")
        if "due_date" in fields:
            changes.append(f"is due {fields['due_date']}" if fields["due_date"] else "has no date")
        if "title" in fields:
            changes.append("was renamed")
        if "description" in fields:
            changes.append("has a new description" if fields["description"] else "has no description")
        if "progress" in fields:
            changes.append(f"is {fields['progress']}% done")
        if depends_on is not None:
            changes.append(f"waits on {len(depends_on)} task{'s' if len(depends_on) != 1 else ''}" if depends_on else "waits on nothing")
        await self._notice(True, f"“{fields.get('title', task.title)}” {', '.join(changes)}.", message.request_id)
        await self._send_state("")

    async def _on_milestone(self, message) -> None:
        """A member adds, changes or removes a milestone by hand. No card, no model."""
        args = message.args
        fields: dict = {}
        if "due" in args:
            due = _date(args.get("due"))
            if due is _INVALID:
                await self._notice(False, "Write the date as YYYY-MM-DD.", message.request_id)
                return
            fields["due_date"] = due.isoformat() if due else None
        if "title" in args or "add" in args:
            title = " ".join(str(args.get("add") or args.get("title") or "").split())
            if not title or len(title) > MAX_TITLE:
                await self._notice(False, f"Name the milestone in a few words (up to {MAX_TITLE} characters).", message.request_id)
                return
            fields["title"] = title
        if "add" in args:
            await self._store().add_milestone(new_id(), fields["title"], fields.get("due_date"))
            await self._notice(True, f"Milestone added: “{fields['title']}”.", message.request_id)
            await self._send_state("")
            return
        milestones = (await self._store().load_state()).milestones
        ref = str(args.get("milestone", "")).strip()
        milestone = next((m for m in milestones if m.milestone_id == ref), None)
        if milestone is None:
            await self._notice(False, "No such milestone.", message.request_id)
            return
        if args.get("remove") is True:
            await self._store().remove_milestone(milestone.milestone_id)
            await self._notice(True, f"Milestone “{milestone.title}” was removed.", message.request_id)
        elif fields:
            await self._store().edit_milestone(milestone.milestone_id, fields)
            await self._notice(True, f"Milestone “{fields.get('title', milestone.title)}” was updated.", message.request_id)
        else:
            await self._notice(False, "Say what to change: the name or the date.", message.request_id)
            return
        await self._send_state("")


_STEPPING_IN = re.compile(r"^(stepping in because|intervengo perch[éèe])\s+", re.IGNORECASE)


def asked_rationale(rationale: str, asked_by: str, it: bool) -> str:
    """A check-in a member asked for: "Asked by Giulia: the booking is due…", not "Stepping in because…"."""
    rest = _STEPPING_IN.sub("", rationale)
    if not asked_by or rest == rationale or not rest:
        return rationale
    lead = f"Chiesto da {asked_by}: " if it else f"Asked by {asked_by}: "
    return lead + rest[0].upper() + rest[1:]


def _checkin_lines(ledger: list[dict], state, members: dict[int, str], now: float) -> list[str]:
    """The CS6 questions of the last 3 days, for the ask prompt: about what, to whom, and the answer so far."""
    tasks = {t.task_id: t for t in state.tasks}
    lines = []
    for row in sorted(ledger, key=lambda r: r.get("asked_at") or 0):
        task = tasks.get(row["task_id"])
        if task is None or not row.get("asked_at") or now - row["asked_at"] > 3 * 86400:
            continue
        hours = max(0, round((now - row["asked_at"]) / 3600))
        answer = row.get("answer") or "no answer yet"
        if answer == "skipped":
            continue
        lines.append(
            f"task_id {task.task_id} ({task.title}, due {row['due_date']}): asked "
            f"{members.get(row.get('member_id'), 'its owner')} {hours} h ago; answer: {answer}"
        )
    return lines[-5:]


def _task_ids(value, tasks) -> list[str] | None:
    """
    The task ids behind a "waits on" list: each item is a task id or the number
    shown in the plan. None when it is not a list or names a task that is not there.
    """
    if not isinstance(value, list):
        return None
    ids: list[str] = []
    for item in value:
        ref = str(item).strip()
        task = next((t for t in tasks if t.task_id == ref), None)
        if task is None and ref.isdigit() and 1 <= int(ref) <= len(tasks):
            task = tasks[int(ref) - 1]
        if task is None:
            return None
        ids.append(task.task_id)
    return ids


def _dependency_refusal(error: DependencyError) -> str:
    if error.kind == "itself":
        return "A task cannot wait on itself."
    if error.kind == "loop":
        return "That would make a loop: the tasks would wait on each other and none could start."
    return "Choose the tasks it waits on from the ones in this plan."


_INVALID = object()


def _member_id(value, members: dict[int, str]):
    """A member's id, None for "nobody" (None, "", "none"), or _INVALID."""
    if value is None or str(value).strip().lower() in ("", "none", "null"):
        return None
    try:
        member_id = int(str(value).strip())
    except ValueError:
        return _INVALID
    return member_id if member_id in members else _INVALID


def _date(value):
    """A date from YYYY-MM-DD, None for "no date" (None, ""), or _INVALID."""
    if value is None or str(value).strip() == "":
        return None
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        return _INVALID


def why_text(answer: WhyAnswer, members: dict[int, str]) -> str:
    """The answer, then its source: each decision with who decided, when, and from which card."""
    return "\n".join([answer.answer, *(_decision_source(d, members) for d in answer.decisions)])



def ask_text(answer: AskAnswer, members: dict[int, str], *, it: bool = False) -> str:
    """
    The answer, then one short "From:" line ("Fonti:" for an Italian group)
    naming what it rests on (tasks, milestones, decisions, documents), so the
    group can check it. No line when the answer rests on nothing saved
    (advice, or "it is not there").
    """
    prefix, task, milestone, decision = sources_label(it)
    sources = [f"{task} “{t.title}”" for t in answer.tasks]
    sources += [f"{milestone} “{m.title}”" for m in answer.milestones]
    sources += [f"{decision} “{d.choice}”" for d in answer.decisions]
    sources += [f"“{name}”" for name in answer.documents]
    # A change on a card needs no sources line: the card shows what changes
    # ("Fonti: attività Frontend Application" under "aggiorno al 30%", 20/11).
    if not sources or answer.action is not None:
        return answer.answer
    return f"{answer.answer}\n{prefix}: {', '.join(sources)}."


def _decision_source(d: Decision, members: dict[int, str]) -> str:
    when = datetime.fromtimestamp(d.decided_at).strftime("%d %b")
    who = members.get(d.decided_by, "a member")
    source = f", card {d.source.split(':', 1)[1]}" if d.source.startswith("proposal:") else ""
    return f"Source: “{d.question}” → {d.choice} (decided by {who} on {when}{source})."
