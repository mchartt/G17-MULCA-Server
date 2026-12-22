"""
CoordinatorRouter: plugs the Group Coordinator into one session.

Design (Decorator pattern, from the GoF catalog): the session's normal router
is the `Conversation` (agents/conversation.py). When the coordinator is ON,
session_components_factory.py wraps that Conversation in a CoordinatorRouter:

    dispatcher --> CoordinatorRouter --route_coordinator()--> coordinator code
                         |
                         +--every other method, unchanged--> Conversation

`__getattr__` forwards every attribute the wrapper does not define to the
Conversation, so all existing messages behave exactly as before. When the
coordinator is OFF there is no wrapper at all.

What it handles:
  coordinator_command  profile | kickoff | state | planning | checkin | task | why | card
                       | language (the language of the coordinator's texts)
                       | charter  (a member edits the charter: a card to confirm)
                       | milestone (a member adds, changes or removes a milestone by hand)
                       | link | unlink | catchup   (linked groups, links.py and catchup.py)
                       | approach (Plan together: ask how the group plans the work, opener.py)
  proposal_response    confirm | reject | take | choose | not_now | helpful
and it answers with coordinator_proposal / coordinator_state / coordinator_notice.

Linked groups (links.py): when a Discord channel is linked to a web space,
the store is the web space's (the group's "home") and every card and state
goes to all the group's open sessions, not only this one. Without `links`
(tests, or the feature not wired) everything is exactly as before.

It is also the session's worker in place of the Conversation (start/close
below, plugged in by session_components_factory.py), so the timed check-in
(checkin_timer.py) starts and stops with the session.

Plan opener (opener.py, CS-OPEN-01): when a charter card is confirmed here,
the opener may ask the group how it wants to plan the work, in the
background; every chat message then passes through `opener.heard`.
"""

from __future__ import annotations

import asyncio
import os
import re
import logging
import time
from collections.abc import Callable
from types import SimpleNamespace
from datetime import date
from typing import Any

from pydantic import ValidationError

from ...protocol.coordinator import (
    CoordinatorCommandMessage,
    CoordinatorMirrorMessage,
    CoordinatorActivityMessage,
    CoordinatorNoticeMessage,
    CoordinatorProposalMessage,
    CoordinatorStateMessage,
    ProposalResponseMessage,
)
from ...protocol.outgoing import AssistantTextMessage
from .attached_files import PASTED, file_id
from .card_requests import CardRequests
from .catchup import CatchUp, channel_of, summary_line
from .checkin_timer import CheckinTimer
from .names import distinct_names, is_web_member_id

from .links import LINKABLE, WEB_PREFIX, GroupLinks, LinkError, LiveGroups
from .models import (
    MAX_DOCUMENT_CHARS,
    MAX_DOCUMENTS,
    MAX_TITLE,
    CharterPayload,
    MemberProfile,
    MilestoneDraft,
    Proposal,
    ProposalKind,
    ProposalStatus,
)
from .opener import PlanOpener, is_question
from .plan_commands import PlanCommands, asked_rationale
from .idea import IdeaWriter
from .open_fact import OpenFactWriter
from .quiet import quiet_request
from .plan_writer import PlanWriter, plan_lines
from .plan_writes import topic_key
from .progress import ProgressMonitor, timezone_from
from .proactive import SETTLE_SECONDS, ProactiveBridge, claim_key
from .proactive_writer import ProactiveWriter
from .wording import italian, localize
from .proposals import ProposalService, new_id
from .reflection import build_reflection, week_of
from .spoken_text import WAIT_SECONDS, SpokenText
from .store import CoordinationStore
from .web_research import WebResearcher
from .writer import LANGUAGES, MAX_RATIONALE_CHARS, ProposalWriter

# How a spoken line is marked in a channel's log: "Ada (voice): ..." (see _on_voice).
VOICE_MARK = " (voice)"

logger = logging.getLogger(__name__)

UNAVAILABLE = "The coordinator is not available right now. Try again in a few minutes."
GROUP_ONLY = "The coordinator works only in a group channel, not in a direct message."
MEMBERS_ONLY = "Only members of this group can use the coordinator here."
# The catch-up recap needs at least two messages to have something to sum up.
RECAP_MIN_MESSAGES = 2
# CS6: how long after a progress question a member's message is still read as
# a possible reply, and how many of their messages per question at most.
LATE_REPLY_SECONDS = 3 * 24 * 3600
LATE_TRIES = 3
# A message asking the other members is not a reply to Cadence (live 20/11:
# "qualcuno ha gli appunti di ieri?" got an answer). Code, not prompt (as F8).
TO_THE_GROUP = re.compile(
    r"^\s*(qualcuno|ragazzi|raga|secondo voi|chi di voi|chi ha|chi può|chi mi|avete|anyone|guys|does anyone|has anyone|who has|who can)\b",
    re.IGNORECASE,
)


def kickoff_on_web() -> str:
    """
    What a Discord or Slack channel with no project answers to a kickoff
    (22/11): a project is created on the web, with its name, description and
    documents, and the channels work on an existing one. Before this a
    kickoff in an unlinked channel made a project that no web space showed,
    and that the channel itself left behind when it was linked later.
    """
    # The web app's address: ours if set, else the one Render gives its service.
    url = (os.environ.get("CADENCE_WEB_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/")
    where = f"in the web app ({url})" if url else "in the web app"
    return (
        f"A project starts {where}: create it there, then paste its invite link here "
        "(Invite in the space, the link ending in /join/CODE). "
        "If your group already has a space, paste its link the same way. "
        "To be the same member here as on the web, connect Discord or Slack in your web profile."
    )


def not_linked_yet() -> str:
    """
    What Cadence answers in a Discord or Slack channel that holds no project
    yet (14/12). Before, the model answered from an empty plan and said the
    project was "to be set up", as if the group's web space did not exist.
    """
    return "This channel is not linked to your group's space yet. " + kickoff_on_web()


MAX_PLACE_CHARS = 100  # a channel's or a server's name (Discord and Slack allow at most this)
WELCOME_DELAY_SECONDS = 12.0  # after the member's first message: Cadence's answer to it comes first
KICKOFF_RUNNING = "A kickoff is already running for this group: its card will appear here."


class CoordinatorRouter:
    def __init__(
        self,
        conversation: Any,
        outbound_queue: asyncio.Queue,
        *,
        store_for: Callable[[str], CoordinationStore],
        writer: ProposalWriter,
        proposal_ttl_seconds: float,
        today: Callable[[], date] = date.today,
        proactive_writer: ProactiveWriter | None = None,
        checkin_interval_seconds: float = 0.0,
        links: GroupLinks | None = None,
        live: LiveGroups | None = None,
        catchup: CatchUp | None = None,
        progress_checkins: bool = False,
        timezone: str = "",
        researcher: WebResearcher | None = None,
        spoken: SpokenText | None = None,
    ) -> None:
        # Set first: __getattr__ below reads it.
        self._conversation = conversation
        self._outbound = outbound_queue
        self._store_for = store_for
        # This group's writers: every model call follows the language the
        # group chose (command "language"), read from its store at each call.
        writer = writer.for_group(self._language)
        if proactive_writer is not None:
            proactive_writer = proactive_writer.for_group(self._language)
        self._writer = writer
        self._ttl = proposal_ttl_seconds
        self._today = today
        self._store: CoordinationStore | None = None
        # Linked groups (links.py). None: this session is its own group.
        self._links = links
        self._live = live
        self._catchup = catchup
        # What was said in the call, corrected before Cadence reads it (None: as heard).
        self._spoken = spoken.for_group() if spoken is not None else None
        # The last spoken line being written down: the next one waits for it, readers too.
        self._writing: asyncio.Task | None = None
        self._home_id: str | None = None
        # One person, one member across channels: this channel's members that
        # are web members (channel id -> (web id, web name)); None = not read yet.
        self._identities: dict[int, tuple[int, str]] | None = None
        # CS6: messages already offered as late replies, per (task, due date).
        self._late_tries: dict[tuple[str, str], int] = {}
        # Lines this router already sent to ask as late replies (text -> time):
        # the same line arriving as a web maybe-ask is then not read twice.
        self._late_read: dict[str, float] = {}
        # Lines the client sent to ask as "maybe" (text -> time), for the same check the other way.
        self._asked: dict[str, float] = {}
        # Members already looked at for the welcome question, and the questions being asked.
        self._welcomed: set[int] = set()
        self._welcomes: set[asyncio.Task] = set()
        self._looks: set[asyncio.Task] = set()  # photos being judged (_start_look)
        # The kickoff running in the background, if any (one per group).
        self._kickoff: asyncio.Task | None = None
        # The reflection being built (it may ask the model for the week's topics).
        self._reflecting: asyncio.Task | None = None
        self._recapping: asyncio.Task | None = None
        # M3: proactive cards (CS5, CS2, CS3), plugged into the policy by wiring.py.
        self.proactive = (
            ProactiveBridge(
                conversation,
                writer=proactive_writer,
                store=self._store_now,
                service=self._service,
                send_proposal=self._send_proposal,
                members=self._roster,
                name_of=lambda speaker: self._roster().get(self._as_web(speaker)),
                today=today,
                # R8: no proactive card while the opener collects the group's answers.
                listening=lambda: self.opener.listening,
                # CS8: a fact the group is stuck on, looked up without being asked.
                open_facts=OpenFactWriter(writer) if researcher is not None else None,
                # CS9: one idea when the group says it is stuck.
                ideas=IdeaWriter(writer),
                researcher=researcher,
                say=self._say,
                activity=self._activity,
                written=self._spoken.written if self._spoken is not None else None,
                settle_seconds=SETTLE_SECONDS,
            )
            if proactive_writer is not None
            else None
        )
        # M4: planning, checkin, task, why (plan_commands.py).
        plan_writer = PlanWriter(writer, research=researcher is not None)
        self._plan = PlanCommands(
            participants=self._roster,
            store=self._store_now,
            service=self._service,
            writer=plan_writer,
            send_proposal=self._send_proposal,
            notice=self._notice,
            send_state=self._send_state,
            unavailable=self._fail,
            today=today,
            recent_chat=self._recent_chat if catchup is not None else None,
            remember=self._remember if catchup is not None else None,
            answered=self._mirror_cadence,
            silent=self._ask_stayed_silent,
            researcher=researcher,
            activity=self._activity,
            keep_document=self._keep_shared,
            charter_from=self._charter_from_file,
        )
        if self.proactive is not None:
            # R11: what the lab's agent would answer in the group chat, Cadence answers.
            self.proactive.set_answer(
                lambda member_id, text: self._plan.answer_late(
                    self._as_web(member_id), text[:500], self._say_unlogged, maybe=False
                )
            )
        # Helpful and "send me this card again": no model, no state change.
        self._cards = CardRequests(store=self._store_now, notice=self._notice)
        # CS-OPEN-01: "How do you want to plan the work?" after the charter.
        self.opener = PlanOpener(
            conversation,
            outbound=outbound_queue,
            store=self._store_now,
            service=self._service,
            writer=writer,
            members=lambda: dict(conversation.participants()),
            language=self._language,
            send_proposal=self._send_proposal,
        )
        # CS6: one short progress question when a deadline is close (progress.py).
        self.progress = (
            ProgressMonitor(
                conversation,
                store=self._store_now,
                members=self._roster,
                write=plan_writer.draft_progress_question,
                say=self._say,
                chat=self._recent_timed,
                busy=self._busy,
                open_card_titles=self._open_card_titles,
                tz=timezone_from(timezone),
            )
            if progress_checkins and catchup is not None
            else None
        )
        # FR15: the check-in on time, while the session is open (off when 0).
        self.checkin_timer = CheckinTimer(
            conversation,
            interval_seconds=checkin_interval_seconds,
            store=self._store_now,
            run_checkin=self._timed_checkin,
            run_progress=self.progress.sweep if self.progress is not None else None,
        )

    def __getattr__(self, name: str) -> Any:
        """Everything not defined here is the Conversation's (see module docstring)."""
        return getattr(self._conversation, name)

    async def start(self) -> None:
        """Session worker: the Conversation first, then the check-in timer."""
        await self._conversation.start()
        self._join_live()
        self.checkin_timer.start()
        # Voice: every spoken turn, once transcribed, is kept and shared (_on_voice).
        listeners = getattr(self._conversation, "transcript_listeners", None)
        if isinstance(listeners, list):
            listeners.append(self._on_voice)

    async def close(self) -> None:
        """Session worker: stop the timer and the opener, then close the Conversation as before."""
        await self.checkin_timer.close()
        await self.opener.close()
        for task in [*self._welcomes, *self._looks]:
            task.cancel()
        await self._spoken_kept()
        if self._spoken is not None:
            self._spoken.close()
        self._leave_live()
        await self._conversation.close()

    async def route_user_text(self, message: Any) -> None:
        """
        A chat message: the Conversation handles it as always, then the
        group's other channels get a copy to show (linked groups only).
        CS6: a message from a member Cadence asked about a task's progress,
        not answered yet, is also read by Cadence as a possible reply, however
        late it comes (before the Conversation, so R10 holds for it).
        """
        await self._load_identities()
        if getattr(message, "offered_to_ask", False):
            # R10 without a race: the client says on the message itself that it
            # also sent it to Cadence's ask, so the claim is there before the
            # intervention agent judges it, whichever of the two arrives first.
            text = getattr(message, "text", "") or ""
            now = time.time()
            self._asked = {k: at for k, at in self._asked.items() if now - at < 120}
            self._asked[claim_key(text)] = now
            if self.proactive is not None:
                self.proactive.claim(text)
        if self.proactive is not None:
            speaker = getattr(message, "speaker", None)
            if isinstance(speaker, int):
                self.proactive.heard(speaker, self._roster().get(self._as_web(speaker), "member"), getattr(message, "text", "") or "", int(time.time() * 1000))
        try:
            await self._late_progress_reply(message)
        except Exception:  # reading a late reply must never break the chat
            logger.exception("%s could not read a late progress reply", self._conversation.conversation_id)
        await self._conversation.route_user_text(message)
        try:
            await self._mirror(message)
        except Exception:  # showing a copy elsewhere must never break the chat
            logger.exception("%s could not mirror a message", self._conversation.conversation_id)
        try:
            self._welcome(message)
        except Exception:  # a welcome must never break the chat
            logger.exception("%s could not welcome a member", self._conversation.conversation_id)
        try:
            self.opener.heard(message)
        except Exception:  # an answer to the opener must never break the chat
            logger.exception("%s plan opener could not read a message", self._conversation.conversation_id)

    async def _mirror(self, message: Any) -> None:
        if self._conversation.is_private or self._conversation.is_ephemeral:
            return  # a direct message never leaves its own channel
        peers = self._peers()
        text = (getattr(message, "text", "") or "").strip()
        if not peers or not text:
            return
        copy = CoordinatorMirrorMessage(
            channel=channel_of(self._conversation.conversation_id),
            # Their web id once they said who they are there (/coordinator me): the web shows them as themselves.
            speaker=self._as_web(message.speaker),
            # The group's name for this member: "Ada (Discord)" when a web "Ada" is someone else (names.py).
            speaker_name=self._roster().get(self._as_web(message.speaker))
            or message.speaker_name
            or self._conversation.participants().get(message.speaker, "member"),
            text=text,
            at=time.time(),
        )
        for peer in peers:
            # Every channel of the group shows every other one's chat (27/11:
            # "all in sync"; it replaces the one-way copy of 21/11). The web
            # space keeps it all; Discord and Slack show each line with its
            # channel's name. No loop: the clients never send the bot's own posts.
            await peer._outbound.put(copy)

    def _welcome(self, message: Any) -> None:
        """
        A member who writes in a linked Discord or Slack channel and has no
        profile yet is asked once what the web app asks at the door: what they
        study, their skills, their hours (decided 22/11). Their answer in the
        chat is read by `ask` and saved as their profile (action "profile").
        In the background, a little later, so Cadence's answer to what they
        wrote comes first.
        """
        here = self._conversation.conversation_id
        speaker = getattr(message, "speaker", None)
        if speaker is None or not here.startswith(LINKABLE) or self._home() == here:
            return
        if self._conversation.is_private or self._conversation.is_ephemeral or speaker in self._welcomed:
            return
        self._welcomed.add(speaker)
        name = getattr(message, "speaker_name", "") or self._conversation.participants().get(speaker, "")
        task = asyncio.create_task(self._ask_profile(self._as_web(speaker), name))
        self._welcomes.add(task)
        task.add_done_callback(self._welcomes.discard)

    async def _ask_profile(self, member_id: int, name: str) -> None:
        try:
            store = self._store_now()
            mark = f"profile_asked:{member_id}"
            if await store.mark(mark) is not None:
                return  # asked before (in this channel or another one of the project)
            known = next((m for m in (await store.load_state()).members if m.member_id == member_id), None)
            if known is not None and (known.discipline or known.skills or known.weekly_hours is not None):
                return  # they have a profile, from the web or from /coordinator profile
            await store.save_mark(mark, 0, time.time())
            await asyncio.sleep(WELCOME_DELAY_SECONDS)
            it = italian(await store.setting("language"), "")
            who = f"{name}, " if name else ""
            await self._say(
                f"{who}benvenuto nel progetto. Per proporti attività adatte a te, scrivimi in una riga cosa studi, "
                "cosa sai fare e quante ore a settimana hai (per esempio: «psicologia, interviste e questionari, 6 ore»)."
                if it else
                f"{who}welcome to the project. So I can suggest tasks that fit you, tell me in one line what you study, "
                "what you are good at and how many hours a week you have (for example: “psychology, interviews and surveys, 6 hours”)."
            )
        except Exception:
            logger.exception("%s could not ask a member for their profile", self._conversation.conversation_id)

    async def _ask_stayed_silent(self, text: str) -> None:
        """A "maybe" Cadence did not answer: the judge's card for that message, if any, is offered now."""
        if self.proactive is None:
            return
        try:
            await self.proactive.release(text)
        except Exception:
            logger.exception("%s could not offer a card after a silent ask", self._conversation.conversation_id)

    async def _on_voice(self, speaker: int, name: str, text: str, ended_at_ms: int) -> None:
        """
        A spoken turn of the group's voice call, transcribed (gpt-4o-transcribe,
        agents/conversation.py). It becomes part of the project like a typed line:
          - kept in this channel's log as "<name> (voice)", so Cadence's ask,
            the catch-up and /coordinator transcript read it;
          - shown in the web space, tagged "<channel> voice", so the web keeps
            the whole talk of the project in one place.
        The proactive cards (CS2, CS3, CS5, CS7) read spoken turns too: their
        strategies list the "audio" modality, so a decision or a task said in
        the call becomes a card to confirm, posted in the text channel.
        """
        text = (text or "").strip()
        if not text or self._conversation.is_private or self._conversation.is_ephemeral:
            return
        await self._load_identities()
        who = self._roster().get(self._as_web(speaker)) or name or "member"
        if self.proactive is not None:
            self.proactive.heard(speaker, who, text, ended_at_ms)
        if self._spoken is None:
            await self._keep_spoken(speaker, who, text)
            return
        # The call goes on at once; the line is written down when corrected, at
        # most a second later, and always after the one said before it.
        corrected = self._spoken.start(text, names=list(self._roster().values()), context=self._spoken_context)
        before = self._writing

        async def write() -> None:
            if before is not None:
                await asyncio.gather(before, return_exceptions=True)
            await self._keep_spoken(speaker, who, await corrected)

        self._writing = asyncio.create_task(write())

    async def _spoken_context(self) -> tuple[list[str], list[str]]:
        """The group's own words and the last lines, for correcting what was heard."""
        state = await self._store_now().load_state()
        words = [t.title for t in state.tasks]
        if state.charter is not None:
            words += state.charter.deliverables
        words += [m.title for m in state.milestones]
        lines = [] if self._catchup is None else await self._catchup.recent_lines(self._conversation.conversation_id, limit=4)
        return words, lines

    async def _spoken_kept(self) -> None:
        """Everything said so far is in the log: corrected if it comes back within a second, else as heard."""
        writing = self._writing
        if writing is None or writing.done():
            return
        await asyncio.wait({writing}, timeout=WAIT_SECONDS)
        if not writing.done() and self._spoken is not None:
            self._spoken.hurry()
            await asyncio.wait({writing}, timeout=WAIT_SECONDS)

    async def _keep_spoken(self, speaker: int, who: str, text: str) -> None:
        if self._catchup is not None:
            await self._catchup.remember(self._conversation.conversation_id, f"{who}{VOICE_MARK}", text, "")
        here = self._conversation.conversation_id
        copy = CoordinatorMirrorMessage(
            channel=f"{channel_of(here)}_voice", speaker=self._as_web(speaker), speaker_name=who, text=text, at=time.time()
        )
        for peer in self._peers():
            if peer._conversation.conversation_id.startswith(WEB_PREFIX):
                await peer._outbound.put(copy)

    async def _on_transcript(self, message: CoordinatorCommandMessage) -> None:
        """/coordinator transcript: the last spoken lines of this channel's voice call, no model call."""
        if self._catchup is None:
            await self._notice(False, "The transcript is not available on this server.", message.request_id)
            return
        await self._spoken_kept()
        minutes = message.args.get("minutes", 60)
        minutes = minutes if isinstance(minutes, int) and 1 <= minutes <= 24 * 60 else 60
        timed = await self._catchup.recent_timed(self._conversation.conversation_id, window=minutes * 60, limit=200)
        lines = [
            f"{time.strftime('%H:%M', time.localtime(at))} {line.replace(VOICE_MARK + ':', ':', 1)}"
            for at, line in timed
            if VOICE_MARK + ":" in line
        ][-40:]
        if not lines:
            await self._notice(True, f"Nothing was said in the voice call in the last {minutes} minutes.", message.request_id)
            return
        await self._notice(True, f"Voice call, last {minutes} minutes:\n" + "\n".join(lines), message.request_id)

    async def _mirror_cadence(self, text: str) -> None:
        """
        What Cadence says in a Discord or Slack channel is shown in the web
        space too (decided 22/11): the web showed the member's question and
        not the answer, so it looked unanswered there. One way, like `_mirror`.
        """
        here = self._conversation.conversation_id
        text = (text or "").strip()
        if not text or here.startswith(WEB_PREFIX) or self._conversation.is_private or self._conversation.is_ephemeral:
            return
        copy = CoordinatorMirrorMessage(channel=channel_of(here), speaker=0, speaker_name="Cadence", text=text, at=time.time())
        try:
            for peer in self._peers():
                await peer._outbound.put(copy)
        except Exception:  # a copy elsewhere must never stop the answer
            logger.exception("%s could not copy Cadence's answer to the group's other channels", here)

    # ------------------------------------------------------------------
    # Entry point, called by events/dispatcher.py
    # ------------------------------------------------------------------

    async def route_coordinator(
        self,
        message: CoordinatorCommandMessage | ProposalResponseMessage,
    ) -> None:
        request_id = getattr(message, "request_id", "")
        if self._conversation.is_private or self._conversation.is_ephemeral:
            await self._notice(False, GROUP_ONLY, request_id)
            return
        # Every command and click needs a member of the group (the client
        # sends the roster first). This also stops non-members from
        # starting paid model calls or reading the project state.
        if message.member_id not in self._conversation.participants():
            await self._notice(False, MEMBERS_ONLY, request_id)
            return
        await self._load_identities()
        if not isinstance(message, ProposalResponseMessage) and message.command == "me":
            try:
                await self._on_me(message)
            except Exception:
                logger.exception("%s could not handle the personal code", self._conversation.conversation_id)
                await self._fail(message.event, request_id)
            return
        if not isinstance(message, ProposalResponseMessage) and message.command == "account":
            try:
                await self._on_account(message)
            except Exception:
                logger.exception("%s could not link an account", self._conversation.conversation_id)
                await self._fail(message.event, request_id)
            return
        # From here on the member acts as their web self, if they said who they are.
        if self._identities:
            message = message.model_copy(update=self._in_web_ids(message))
        try:
            if isinstance(message, ProposalResponseMessage) and message.action == "helpful":
                await self._cards.helpful(message)
            elif isinstance(message, ProposalResponseMessage):
                await self._on_response(message)
            elif message.command == "card":
                await self._cards.card(message)
            elif message.command == "profile":
                await self._on_profile(message)
            elif message.command == "kickoff":
                await self._start_kickoff(message)
            elif message.command in ("planning", "checkin", "task", "milestone", "why", "ask") and await self._empty_channel():
                # Nothing to plan or answer from: say how to link, no model call.
                # A "maybe" (the name mid-sentence) stays silent.
                # So does a file shared without calling Cadence (args.unasked).
                quiet = message.command == "ask" and (message.args.get("maybe") is True or message.args.get("unasked") is True)
                await self._notice(True, "" if quiet else not_linked_yet(), request_id)
            elif message.command in ("planning", "checkin", "task", "milestone", "why", "ask"):
                maybe = message.command == "ask" and message.args.get("maybe") is True
                if message.command == "ask" and self.proactive is not None:
                    quiet = quiet_request(str(message.args.get("question", "")))
                    if quiet is not None:
                        await self.proactive.set_quiet(quiet)  # R13; the answer itself goes on as usual
                if message.command == "ask" and message.args.get("chat") is not True:
                    # Only a follow-up also goes on as user_text (the client sets
                    # args.chat), which mirrors it. Every other ask, sure or
                    # "maybe" ("I think Cadence is right", the name mid-sentence),
                    # gets its copy for the group's other channels here
                    # (args.said: the message as written). Until 14/12 a "maybe"
                    # was assumed to come as user_text too, so a line naming
                    # Cadence mid-sentence never reached the other channels.
                    said = str(message.args.get("said") or message.args.get("question") or "")
                    try:
                        await self._mirror(SimpleNamespace(speaker=message.member_id, speaker_name="", text=said))
                    except Exception:  # a copy elsewhere must never stop the answer
                        logger.exception("%s could not mirror a message to Cadence", self._conversation.conversation_id)
                if maybe:
                    # Read once: the same line arriving next as user_text is not
                    # offered again as a late CS6 reply (with or without the bridge).
                    now = time.time()
                    self._asked = {k: at for k, at in self._asked.items() if now - at < 120}
                    self._asked[claim_key(str(message.args.get("question", "")))] = now
                if maybe and self.proactive is not None:
                    # R10: this message is Cadence's to answer (or to leave
                    # unanswered); the lab's agent must not reply to it too.
                    self.proactive.claim(str(message.args.get("question", "")))
                late = maybe and time.time() - self._late_read.get(claim_key(str(message.args.get("question", ""))), 0) < 120
                if late:
                    # Already read as a late progress reply (its user_text came first): once is enough.
                    await self._notice(True, "", request_id)
                elif maybe and self.opener.listening and not is_question(str(message.args.get("question", ""))):
                    # R8 for the chat too: the members are answering "How do you
                    # want to plan the work?"; their lines go to the opener, not
                    # to an ask reply or a task card. Silence, no model call.
                    # A question is not an answer to the opener (opener.is_question):
                    # "ok good, whats the goal", written to Cadence right after its
                    # reply, is answered as usual (Slack, 21/11: it got "I'm
                    # listening for about a minute more" instead of the goal).
                    await self._notice(True, "", request_id)
                else:
                    await self._plan.handle(message)
            elif message.command == "look":
                self._start_look(message)
            elif message.command == "language":
                await self._on_language(message)
            elif message.command == "charter":
                await self._on_charter(message)
            elif message.command == "link":
                await self._on_link(message)
            elif message.command == "unlink":
                await self._on_unlink(message)
            elif message.command == "place":
                if self._name_channel(message):
                    await self._send_state("")
                await self._notice(True, "", request_id)
            elif message.command == "catchup":
                await self._on_catchup(message)
            elif message.command == "transcript":
                await self._on_transcript(message)
            elif message.command == "approach":
                await self._on_approach(message)
            elif message.command == "document":
                await self._on_document(message)
            elif message.command == "reflection":
                await self._start_reflection(message)
            elif message.command == "progress":
                # CS6 on request of the adapter (a group with a deadline near
                # and no session since a restart): the same sweep as the timer.
                if self.progress is not None:
                    await self.progress.sweep()
                await self._notice(True, "", request_id)
            else:  # "state"
                await self._send_state(request_id)
        except Exception:
            await self._fail(message.event, request_id)

    def _start_look(self, message) -> None:
        """
        A photo shared without calling Cadence: is it asked to look at it?
        On its own, so the chat goes on meanwhile. Nothing is kept, shown or
        copied to the other channels: the message goes on by its usual way.
        """

        async def judge() -> None:
            try:
                look = not await self._empty_channel() and await self._plan.asks_to_look(message)
            except Exception:
                logger.exception("%s could not judge a photo", self._conversation.conversation_id)
                look = False
            await self._outbound.put(CoordinatorNoticeMessage(ok=True, text="", request_id=message.request_id, look=look))

        task = asyncio.create_task(judge())
        self._looks.add(task)
        task.add_done_callback(self._looks.discard)

    async def wait_for_background(self) -> None:
        """Wait for a running kickoff or proactive draft (used by tests and at shutdown)."""
        if self._kickoff is not None:
            await asyncio.gather(self._kickoff, return_exceptions=True)
        if self._reflecting is not None:
            await asyncio.gather(self._reflecting, return_exceptions=True)
        if self._recapping is not None:
            await asyncio.gather(self._recapping, return_exceptions=True)
        if self._welcomes:
            await asyncio.gather(*self._welcomes, return_exceptions=True)
        if self._looks:
            await asyncio.gather(*self._looks, return_exceptions=True)
        if self.proactive is not None:
            await self.proactive.wait()
        await self._plan.wait()

    async def _fail(self, event: str, request_id: str) -> None:
        """Project rule: a coordinator error never breaks the chat."""
        logger.exception(
            "%s coordinator failed on %s",
            self._conversation.conversation_id,
            event,
        )
        await self._notice(False, UNAVAILABLE, request_id)

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    async def _on_profile(self, message: CoordinatorCommandMessage) -> None:
        """A member writes their own profile (their action, not the model's)."""
        participants = self._conversation.participants()
        args = message.args
        skills = args.get("skills", [])
        if isinstance(skills, str):  # "python, react" from a slash command
            skills = [s.strip() for s in skills.split(",") if s.strip()]
        try:
            profile = MemberProfile(
                member_id=message.member_id,
                display_name=args.get("display_name") or participants[message.member_id],
                discipline=args.get("discipline", ""),
                skills=skills,
                weekly_hours=args.get("weekly_hours"),
                background=str(args.get("background") or "").strip(),
            )
        except ValidationError as exc:
            await self._notice(False, f"Profile not saved: {_first_error(exc)}", message.request_id)
            return
        await self._store_now().upsert_member(profile)
        await self._notice(True, "Profile saved.", message.request_id)
        await self._send_state(message.request_id)

    async def _language(self) -> str:
        """The language this group chose ("" = none). Never stops a model call."""
        try:
            return await self._store_now().setting("language")
        except Exception:
            logger.exception("%s could not read the group's language", self._conversation.conversation_id)
            return ""

    async def _on_language(self, message: CoordinatorCommandMessage) -> None:
        """A member chooses the language of the coordinator's texts (their action)."""
        code = str(message.args.get("language", "")).strip().lower()
        if code == "auto":
            code = ""
        if code and code not in LANGUAGES:
            await self._notice(False, "Choose English (en), Italian (it) or auto.", message.request_id)
            return
        await self._store_now().save_setting("language", code)
        text = f"Cadence now writes in {LANGUAGES[code]}." if code else "Cadence now follows the language of the chat."
        await self._notice(True, text, message.request_id)
        await self._send_state("")

    async def _keep_document(self, name: str, text: str, member_id: int | None, file: str = "") -> str:
        """
        Keep one document's text, and the id of its file; "" if kept, else why not. Names and text are
        trimmed to the limits; empty ones and documents past MAX_DOCUMENTS are refused.
        """
        name = " ".join(name.split())[:MAX_TITLE]
        text = text.strip()[:MAX_DOCUMENT_CHARS]
        if not name or not text:
            return "A document needs a name and some text."
        store = self._store_now()
        if len((await store.load_state()).documents) >= MAX_DOCUMENTS:
            return f"A project keeps up to {MAX_DOCUMENTS} documents: remove one first."
        await store.add_document(new_id(), name, text, member_id, time.time(), file)
        return ""

    async def _keep_shared(self, name: str, text: str, member_id: int, file: str = "") -> str:
        """
        A file shared in the chat, kept as a document ("" or why not). The same
        name again is a new version and takes the older one's place, except
        Discord's "message.txt", the name of every long paste.
        """
        if name == PASTED:
            taken = {d.name for d in (await self._store_now().load_state()).documents}
            number = 2
            while name in taken:
                name, number = f"message ({number}).txt", number + 1
        elif await self._store_now().replace_document(new_id(), name, text, member_id, time.time(), file):
            await self._send_state("")
            return ""
        refused = await self._keep_document(name, text, member_id, file)
        if not refused:
            await self._send_state("")
        return refused

    async def _charter_from_file(self, member_id: int, text: str, channel: str) -> bool:
        """The assignment shared in the chat of a project with no goal yet: its charter card, as with a kickoff."""
        if self._kickoff is not None and not self._kickoff.done():
            return False
        draft = await self._writer.draft_charter(text, today=self._today())
        if draft is None:
            return False
        await self._post_charter(draft, member_id, channel)
        return True

    async def _on_document(self, message: CoordinatorCommandMessage) -> None:
        """
        A member adds or removes a document Cadence reads as project context,
        or asks for its text (the Library opens it when there is no original
        file). Their own action: no card, no model.
        """
        args = message.args
        if isinstance(args.get("add"), dict):
            name = str(args["add"].get("name", ""))
            refused = await self._keep_document(
                name, str(args["add"].get("text", "")), message.member_id, file_id(args["add"].get("file"))
            )
            if refused:
                await self._notice(False, refused, message.request_id)
                return
            await self._notice(True, f"Cadence now reads “{' '.join(name.split())[:MAX_TITLE]}”.", message.request_id)
        elif args.get("remove"):
            if not await self._store_now().remove_document(str(args["remove"])):
                await self._notice(False, "No such document in this project.", message.request_id)
                return
            await self._notice(True, "Document removed: Cadence no longer reads it.", message.request_id)
        elif args.get("read"):
            text = await self._store_now().document_text(str(args["read"]))
            await self._notice(text is not None, "No such document in this project." if text is None else text, message.request_id)
            return
        else:
            await self._notice(False, "Say which document to add or remove.", message.request_id)
            return
        await self._send_state("")

    async def _on_charter(self, message: CoordinatorCommandMessage) -> None:
        """
        A member edits the charter by hand: goal and deliverables as they
        wrote them, the milestones as they are. No model call. Like every
        change to the charter it becomes a card, and it is saved only when
        a member confirms it.
        """
        state = await self._store_now().load_state()
        deliverables = message.args.get("deliverables", [])
        if isinstance(deliverables, str):  # one per line, or ";"-separated, from a slash command
            deliverables = deliverables.replace(";", "\n").split("\n")
        try:
            payload = CharterPayload(
                goal=" ".join(str(message.args.get("goal", "")).split()),
                deliverables=[" ".join(str(d).split()) for d in deliverables if str(d).strip()],
                milestones=[MilestoneDraft(title=m.title, due_date=m.due_date) for m in state.milestones],
            )
        except (ValidationError, TypeError) as exc:
            reason = _first_error(exc) if isinstance(exc, ValidationError) else "write the deliverables as a list"
            await self._notice(False, f"Charter not changed: {reason}", message.request_id)
            return
        if state.charter is not None and (payload.goal, payload.deliverables) == (state.charter.goal, state.charter.deliverables):
            await self._notice(False, "Nothing changed: the goal and deliverables are the same as now.", message.request_id)
            return
        name = self._roster().get(message.member_id, "A member")
        proposal = await self._service().create(
            ProposalKind.CHARTER,
            payload,
            rationale=f"{name} edited the goal and deliverables."[:MAX_RATIONALE_CHARS],
            origin_channel=message.channel,
        )
        await self._send_proposal(proposal)
        await self._notice(True, "Charter card posted: it is saved when a member confirms it.", message.request_id)

    async def _start_kickoff(self, message: CoordinatorCommandMessage) -> None:
        """
        Start a kickoff without waiting for it. The session reads its
        messages one at a time (session_runtime.py receive_loop): waiting
        here for the model would freeze the group's chat and voice. One
        kickoff at a time per group, so a retry cannot make two cards.
        """
        if self._conversation.conversation_id.startswith(LINKABLE) and self._home() == self._conversation.conversation_id:
            await self._notice(False, kickoff_on_web(), message.request_id)
            return
        text = str(message.args.get("text", "")).strip()
        if not text:
            await self._notice(False, "Paste the text of the assignment to start.", message.request_id)
            return
        if self._kickoff is not None and not self._kickoff.done():
            await self._notice(False, KICKOFF_RUNNING, message.request_id)
            return
        # The description and the documents of the setup desk stay as project
        # context, so Cadence can read them again when someone asks later.
        description = str(message.args.get("description", "")).strip()
        if description:
            await self._keep_document("Project description", description, message.member_id)
        for document in message.args.get("documents") or []:
            if isinstance(document, dict):
                await self._keep_document(
                    str(document.get("name", "")), str(document.get("text", "")), message.member_id,
                    file_id(document.get("file")),
                )
        if description or message.args.get("documents"):
            await self._send_state("")  # the Library shows them now, not after the next change
        self._kickoff = asyncio.create_task(self._run_kickoff(message, text))

    async def _run_kickoff(self, message: CoordinatorCommandMessage, text: str) -> None:
        """Assignment text in, charter proposal card out (runs in the background)."""
        try:
            await self._on_kickoff(message, text)
        except Exception:
            await self._fail(message.event, message.request_id)

    async def _post_charter(self, draft, member_id: int, channel: str) -> None:
        # A member started the kickoff: the card says who asked, not "Stepping in because".
        asker = self._roster().get(member_id, "")
        it = italian(await self._store_now().setting("language"), draft.rationale)
        proposal = await self._service().create(
            ProposalKind.CHARTER,
            draft.payload,
            rationale=asked_rationale(draft.rationale, asker, it),
            origin_channel=channel,
        )
        await self._send_proposal(proposal)

    async def _on_kickoff(self, message: CoordinatorCommandMessage, text: str) -> None:
        draft = await self._writer.draft_charter(text, today=self._today())
        if draft is None:
            await self._notice(False, UNAVAILABLE, message.request_id)
            return
        await self._post_charter(draft, message.member_id, message.channel)
        await self._notice(
            True,
            "Charter card posted: any member can confirm or reject it.",
            message.request_id,
        )

    async def _on_response(self, message: ProposalResponseMessage) -> None:
        before = {t.task_id for t in (await self._store_now().load_state()).tasks}
        outcome = await self._service().respond(
            message.proposal_id,
            action=message.action,
            member_id=message.member_id,
            participants=self._roster(),
            option=message.option,
        )
        if outcome.proposal is not None:
            # Every channel redraws the card (applied, rejected, expired...).
            await self._send_proposal(outcome.proposal)
        language = await self._store_now().setting("language")
        said = outcome.proposal.rationale if outcome.proposal is not None else ""
        await self._notice(outcome.ok, localize(outcome.message, italian(language, said)), message.request_id)
        if outcome.ok:
            await self._send_state("")
            proposal = outcome.proposal
            if proposal is not None and proposal.kind is ProposalKind.CHARTER and proposal.status is ProposalStatus.APPLIED:
                # In the background: the click's answer and state go out first.
                self.opener.after_charter(message.channel)
            if proposal is not None and proposal.kind is ProposalKind.PLAN and proposal.status is ProposalStatus.APPLIED:
                # A confirmed plan adds tasks: look for likely dependencies among them, in the background.
                added = [t.task_id for t in (await self._store_now().load_state()).tasks if t.task_id not in before]
                self._plan.suggest_dependencies(added, message.channel)
            if proposal is not None and proposal.kind is ProposalKind.BLOCKER and proposal.status is ProposalStatus.APPLIED:
                # A confirmed dependency can add tasks nobody owns: ask who takes them, with a card.
                added = [t.task_id for t in (await self._store_now().load_state()).tasks if t.task_id not in before]
                self._plan.suggest_owners(added, message.channel, evidence=proposal.payload["context"]["evidence"])

    async def _on_approach(self, message: CoordinatorCommandMessage) -> None:
        """"Plan together": ask how the group plans the work, now (a member's action)."""
        if self.opener.on_demand(message.channel):
            await self._notice(True, "Cadence asked the group how it wants to plan the work.", message.request_id)
        else:
            await self._notice(False, "Cadence is already listening to your answers about how to plan the work.", message.request_id)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _store_now(self) -> CoordinationStore:
        """The store of this group (its home's file), opened on first use."""
        if self._store is None:
            self._store = self._store_for(self._home())
            self._join_live()
        return self._store

    def _home(self) -> str:
        """The conversation that holds the project state: the web space if linked."""
        if self._home_id is None:
            cid = self._conversation.conversation_id
            self._home_id = self._links.home(cid) if self._links is not None else cid
        return self._home_id

    async def _empty_channel(self) -> bool:
        """A Discord or Slack channel not linked to a web space, with no project of its own."""
        here = self._conversation.conversation_id
        if not here.startswith(LINKABLE) or self._home() != here:
            return False
        state = await self._store_now().load_state()
        return state.charter is None and not state.tasks and not state.milestones and not state.decisions

    def _join_live(self) -> None:
        if self._live is not None:
            self._live.join(self._home(), self)

    def _leave_live(self) -> None:
        if self._live is not None and self._home_id is not None:
            self._live.leave(self._home_id, self)

    def _rehome(self) -> None:
        """After link/unlink: forget the old home, pick up the new one."""
        self._leave_live()
        self._home_id = None
        self._store = None
        self._identities = None
        self._store_now()

    def _peers(self) -> list["CoordinatorRouter"]:
        """The other open sessions of this group (linked channels), not this one."""
        if self._live is None:
            return []
        return [r for r in self._live.of(self._home()) if r is not self]

    def _roster(self) -> dict[int, str]:
        """
        Everyone in the group's open sessions, this channel's members first,
        each under a name no other member has (names.py: "Ada (Discord)" and
        "Ada (Web)" are two people; the same person is one id after
        /coordinator me). Cards, the plan, ask and the model all read it.
        """
        entries = [(m, n, c) for m, (n, c) in self._own_members_with_channel().items()]
        for peer in self._peers():
            entries += [(m, n, c) for m, (n, c) in peer._own_members_with_channel().items()]
        return distinct_names(entries)

    def _own_members_with_channel(self) -> dict[int, tuple[str, str]]:
        """This channel's members as (name, channel); one who claimed a web identity is a web member."""
        here = channel_of(self._conversation.conversation_id)
        known = self._identities or {}
        members: dict[int, tuple[str, str]] = {}
        for member_id, name in self._conversation.participants().items():
            web = known.get(member_id)
            members[web[0] if web else member_id] = (web[1], "web") if web else (name, here)
        return members

    def _own_members(self) -> dict[int, str]:
        """This channel's members, each under their web identity when they claimed one (_on_me)."""
        known = self._identities or {}
        members: dict[int, str] = {}
        for member_id, name in self._conversation.participants().items():
            web = known.get(member_id)
            members[web[0] if web else member_id] = web[1] if web else name
        return members

    def _as_web(self, member_id: int) -> int:
        """The member's web id if they said who they are on the web, else their id here."""
        web = (self._identities or {}).get(member_id)
        return web[0] if web else member_id

    def _in_web_ids(self, message: Any) -> dict[str, Any]:
        """
        The fields of a command or click that name a member of this channel,
        rewritten to web ids: who sends it, and an owner written in its
        arguments ("owner" of a task, "owner_id" of each planning item).
        """
        changes: dict[str, Any] = {"member_id": self._as_web(message.member_id)}
        args = getattr(message, "args", None)
        if isinstance(args, dict):
            args = dict(args)
            if isinstance(args.get("owner"), int):
                args["owner"] = self._as_web(args["owner"])
            if isinstance(args.get("items"), list):
                args["items"] = [
                    {**item, "owner_id": self._as_web(item["owner_id"])}
                    if isinstance(item, dict) and isinstance(item.get("owner_id"), int) else item
                    for item in args["items"]
                ]
            changes["args"] = args
        return changes

    async def _load_identities(self) -> None:
        if self._identities is not None:
            return
        try:
            self._identities = await self._store_now().identities(self._conversation.conversation_id)
        except Exception:  # never a reason to drop a message: everyone stays who they are here
            logger.exception("%s could not read the members' web identities", self._conversation.conversation_id)
            self._identities = {}

    def _names(self) -> dict[str, str]:
        """
        Member id -> name for the whole group, sent with every card and state
        (additive). A channel cannot mention a member of another channel, so
        it writes this name instead.
        """
        return {str(member_id): name for member_id, name in self._roster().items()}

    # ------------------------------------------------------------------
    # Linked groups
    # ------------------------------------------------------------------

    async def _on_link(self, message: CoordinatorCommandMessage) -> None:
        if self._links is None:
            await self._notice(False, "Linking channels is not available on this server.", message.request_id)
            return
        left = self._peers()  # the group it was linked to before, if any
        try:
            home = self._links.link(
                self._conversation.conversation_id,
                str(message.args.get("code", "")),
                member_id=message.member_id,
            )
        except LinkError as exc:
            await self._notice(False, str(exc), message.request_id)
            return
        self._name_channel(message)
        self._rehome()
        logger.info("%s linked to %s", self._conversation.conversation_id, home)
        await self._notice(
            True,
            "Linked to the web space: one conversation for the whole group. What you write here also "
            "shows on the web (and in the other linked channels), and what they write shows here under "
            "each person's name. Plan, tasks, decisions and cards are shared. I read this channel only to "
            "spot missing owners, blockers and open decisions; I never read direct messages, and "
            "`/coordinator unlink` stops me. To be yourself everywhere, connect your Discord or Slack "
            "account in your profile on the web app.",
            message.request_id,
        )
        await self._send_state(message.request_id)
        if left and left[0]._home() != self._home():  # moved to another space: the old one no longer lists it
            await left[0]._send_state("")

    def _name_channel(self, message: CoordinatorCommandMessage) -> bool:
        """
        Keep what this linked channel is called, for the web app's list of
        linked channels. True when it changed (a new link, or a renamed channel).
        """
        name, server = (str(message.args.get(key) or "").strip()[:MAX_PLACE_CHARS] for key in ("name", "server"))
        if self._links is None or not name:
            return False
        return self._links.rename(self._conversation.conversation_id, name, server)

    async def _on_me(self, message: CoordinatorCommandMessage) -> None:
        """
        One person, one member across channels. On the web, with no code: a
        personal code (single use, 15 minutes) for the member who asks. In a
        linked Discord or Slack channel, with that code: this channel's member
        IS that web member from now on (tasks, profile, cards, questions).
        Only the person logged in on the web can get a code, so nobody can
        take a teammate's place without that teammate handing it over.
        """
        here = self._conversation.conversation_id
        on_web = here.startswith(WEB_PREFIX)
        code = "".join(str(message.args.get("code", "")).split()).upper()
        request_id = message.request_id
        if on_web:
            if code:
                await self._notice(False, "Write this code in Discord or Slack, not here: /coordinator me " + code, request_id)
                return
            name = self._conversation.participants().get(message.member_id, "member")
            fresh = await self._store_now().new_identity_code(message.member_id, name, time.time())
            await self._notice(
                True,
                f"Your personal code is {fresh}. In the Discord or Slack channel of this project write: "
                f"/coordinator me {fresh}. It works once and for 15 minutes; never share it: whoever "
                "uses it acts as you.",
                request_id,
            )
            return
        if self._home() == here:
            await self._notice(False, "Link this channel to the web space first: /coordinator link <invite code>.", request_id)
            return
        if not code:
            # No code: this member gets one here, to use in the project's OTHER
            # channel (22/11: the same person on Discord and on Slack was two
            # members unless they also had a web account). Whoever uses the
            # code there becomes this member; if this member is already a web
            # member here, the code is for that web member.
            name = self._roster().get(self._as_web(message.member_id)) or self._conversation.participants().get(message.member_id, "member")
            fresh = await self._store_now().new_identity_code(self._as_web(message.member_id), name, time.time())
            await self._notice(
                True,
                f"Your personal code is {fresh}. In the other channel of this project (Slack or Discord) write: "
                f"/coordinator me {fresh}, and you are the same member in both. It works once and for 15 minutes; "
                "never share it: whoever uses it acts as you. If you use the web app, get the code there instead.",
                request_id,
            )
            return
        claimed = await self._store_now().claim_identity(code, here, message.member_id, time.time())
        if claimed is not None and claimed[0] == message.member_id:
            claimed = None  # their own code, used where they got it: nothing to join
        if claimed is None:
            await self._notice(False, "This code is not valid any more. Get a new one in the web app.", request_id)
            return
        self._identities = None
        await self._load_identities()
        logger.info("%s member %s is web member %s", here, message.member_id, claimed[0])
        await self._notice(
            True,
            f"Done: here you are {claimed[1]}, the same member as in the channel where you got the code. Your tasks, profile and "
            "cards follow you on both.",
            request_id,
        )
        await self._send_state(request_id)

    async def _on_account(self, message: CoordinatorCommandMessage) -> None:
        """
        One person, one member, without codes (30/11). The web adapter sends
        this after the member signed in with Discord or Slack from their web
        profile, so the platform itself proved the account is theirs:
        args.account = that account's member id (a Discord user id, or a
        Slack id as an integer), args.remove = true to disconnect it. Only a
        web space accepts it, and only for the member who sends it.
        """
        here = self._conversation.conversation_id
        request_id = message.request_id
        if not here.startswith(WEB_PREFIX):
            await self._notice(False, "Connect your Discord or Slack account from your profile in the web app.", request_id)
            return
        account = message.args.get("account")
        if isinstance(account, bool) or not isinstance(account, int) or is_web_member_id(account) or account <= 0:
            await self._notice(False, "This account cannot be connected.", request_id)
            return
        store = self._store_now()
        if message.args.get("remove") is True:
            removed = await store.unlink_account(message.member_id, account)
            text = "Disconnected." if removed else "This account was not connected to you."
        else:
            name = self._conversation.participants().get(message.member_id) or self._roster().get(message.member_id) or "member"
            await store.link_account(account, message.member_id, name, time.time())
            removed, text = True, f"Connected: on Discord and Slack you are {name} too."
        # Every open session of the group reads the identities again.
        for router in [self, *self._peers()]:
            router._identities = None
            await router._load_identities()
        logger.info("%s web member %s %s account %s", here, message.member_id, "linked" if removed else "kept", account)
        await self._notice(removed, text, request_id)
        await self._send_state(request_id)

    async def _on_unlink(self, message: CoordinatorCommandMessage) -> None:
        left = self._peers()
        if self._links is None or self._links.unlink(self._conversation.conversation_id) is None:
            await self._notice(False, "This channel is not linked to a web space.", message.request_id)
            return
        self._rehome()
        await self._notice(
            True,
            "Unlinked: this channel has its own plan again. The web space keeps the shared one.",
            message.request_id,
        )
        await self._send_state(message.request_id)
        if left:  # the group this channel left no longer lists it (it reaches all of them)
            await left[0]._send_state("")

    async def _on_catchup(self, message: CoordinatorCommandMessage) -> None:
        if self._catchup is None:
            await self._notice(False, "Catch up is not available on this server.", message.request_id)
            return
        if message.args.get("seen") is True:
            # The member closed the catch-up (web): the next one starts now.
            await self._catchup.seen(
                store=self._store_now(), conversation_id=self._conversation.conversation_id, member_id=message.member_id
            )
            await self._notice(True, "You are caught up.", message.request_id)
            return
        if message.args.get("recap") is True:
            # The recap asks the model for the topics: in the background, like the reflection.
            if self._recapping is not None and not self._recapping.done():
                await self._notice(False, "Cadence is already writing your recap.", message.request_id)
                return
            self._recapping = asyncio.create_task(self._run_catchup(message, recap=True))
            return
        await self._run_catchup(message, recap=False)

    async def _run_catchup(self, message: CoordinatorCommandMessage, *, recap: bool) -> None:
        """
        The catch-up since the member's last one, or since `args.since` (a day
        the member chose). With `recap`, also "In brief": the topics of those
        messages, summed up by the model from the messages only (the same
        writer as the reflection's topics); without enough messages, none.
        """
        try:
            since = message.args.get("since")
            group = self._links.group(self._home()) if self._links is not None else [self._home()]
            await self._spoken_kept()
            result = await self._catchup.build(
                store=self._store_now(),
                conversation_id=self._conversation.conversation_id,
                group=group,
                member_id=message.member_id,
                since=float(since) if isinstance(since, (int, float)) else None,
                move_mark=message.args.get("peek") is not True,
            )
            if recap:
                places = [result.get("here") or {"messages": []}, *result["elsewhere"]]
                lines = [f"{m['speaker']}: {m['text']}" for place in places for m in place["messages"]]
                state = await self._store_now().load_state()
                plan = plan_lines(state, self._roster()) if state.tasks else ""
                recap = (
                    await PlanWriter(self._writer).draft_recap(lines, plan=plan)
                    if len(lines) >= RECAP_MIN_MESSAGES
                    else None
                )
                result["recap"] = recap or {"overview": "", "topics": [], "open": []}
                result["topics"] = result["recap"]["topics"]  # older clients read the topics only
            # The group's language, or the language its messages are in.
            places = [result.get("here") or {"messages": []}, *result["elsewhere"]]
            sample = " ".join(m["text"] for place in places for m in place["messages"][-10:])
            it = italian(await self._store_now().setting("language"), sample)
            await self._outbound.put(
                CoordinatorNoticeMessage(
                    ok=True, text=summary_line(result, it=it), request_id=message.request_id, catchup=result
                )
            )
        except Exception:
            if not recap:
                raise
            await self._fail(message.event, message.request_id)

    async def _late_progress_reply(self, message: Any) -> bool:
        """
        The speaker owes an answer to a CS6 question (asked < LATE_REPLY_SECONDS
        ago, no answer recorded): offer this message to `ask` as "maybe" and
        post the answer in the chat. At most LATE_TRIES messages per question,
        so a member who talks about other things does not cost a call each time.
        """
        if self.progress is None or self._conversation.is_private or self._conversation.is_ephemeral:
            return False
        text = (getattr(message, "text", "") or "").strip()
        speaker = getattr(message, "speaker", None)
        if not text or speaker is None:
            return False
        speaker = self._as_web(speaker)  # the plan knows them by their web id
        if self.proactive is not None and self.proactive.is_claimed(text):
            return False  # the web already offered it to ask as a follow-up: read once
        if time.time() - self._asked.get(claim_key(text), 0) < 120:
            return False  # the same, without the proactive bridge
        if TO_THE_GROUP.search(text):
            return False
        now = time.time()
        rows = [
            r for r in await self._store_now().progress_checkins()
            if r.get("member_id") == speaker and r.get("asked_at") and not r.get("answer")
            and now - r["asked_at"] < LATE_REPLY_SECONDS
        ]
        if not rows:
            return False
        key = (rows[-1]["task_id"], rows[-1]["due_date"])
        if self._late_tries.get(key, 0) >= LATE_TRIES:
            return False
        if not self._plan.answer_late(speaker, text[:500], self._say_unlogged):
            return False
        self._late_tries[key] = self._late_tries.get(key, 0) + 1
        if self.proactive is not None:
            self.proactive.claim(text)  # R10: the lab's agent does not answer it too
        self._late_read = {k: at for k, at in self._late_read.items() if now - at < 120}
        self._late_read[claim_key(text)] = now
        return True

    async def _say_unlogged(self, text: str) -> None:
        """Post an answer whose words ask already wrote into the chat's memory."""
        await self._post_text(text)

    def _busy(self) -> str:
        """Why a time-driven message must wait (a card draft, the opener, a member's request), or ""."""
        if self.proactive is not None:
            reason = self.proactive.busy()
            if reason:
                return reason
        if self.opener.listening:
            return "R8 the plan opener is listening"
        if self._plan.busy:
            return "a member's request is running"
        return ""

    async def _timed_checkin(self) -> bool:
        """
        The interval check-in card, under the same shared budget as every
        unsolicited message: it waits while something else runs, and once
        posted it counts for the cards' spacing (R4) like any proactive card.
        """
        if self._busy():
            return False
        posted = await self._plan.timed_checkin()
        if posted:
            store = self._store_now()
            previous = await store.mark("proactive")
            await store.save_mark("proactive", previous[0] if previous else 0, time.time())
        return posted

    async def _open_card_titles(self) -> set[str]:
        """Titles and topics of the cards waiting for a click (CS6 asks nothing a card already covers)."""
        keys: set[str] = set()
        for card in await self._store_now().open_proposals(time.time()):
            payload = card.payload or {}
            for value in (payload.get("title"), (payload.get("context") or {}).get("topic")):
                if value:
                    keys.add(topic_key(str(value)))
        return keys

    async def _say(self, text: str) -> None:
        """Cadence speaks unasked in the group chat (a CS6 question): shown, remembered, heard by the observer."""
        await self._post_text(text)
        if self._catchup is not None:
            await self._catchup.remember(self._conversation.conversation_id, "Cadence", "", text)

    async def _post_text(self, text: str) -> None:
        if getattr(self._conversation, "is_answering", False):
            # Never in the middle of the main agent's answer: the two texts would mix.
            wait_until_idle = getattr(self._conversation, "wait_until_idle", None)
            if wait_until_idle is not None:
                await wait_until_idle()
        await self._outbound.put(AssistantTextMessage(text=text, is_final=True, modality="text"))
        await self._mirror_cadence(text)
        tell_observers = getattr(self._conversation, "tell_observers", None)
        if tell_observers is not None:
            await tell_observers(f"Cadence: {text}")

    async def _recent_timed(self) -> list[tuple[float, str]]:
        # Three days: the CS6 question sees Cadence's earlier questions (to vary
        # its opening) and whether the task was discussed (CHAT_HOURS filters).
        await self._spoken_kept()
        return await self._catchup.recent_timed(self._conversation.conversation_id, window=3 * 24 * 3600, limit=60)

    async def _recent_chat(self) -> list[str]:
        """
        The group's last lines, so Cadence answers within the conversation:
        this channel's, and those of the channels linked to the same project,
        in time order, the others marked with their channel ("[discord] Mati:
        ..."). Before, Cadence read this channel only: on 21/11 a task was
        added from Discord, and asked on the web "someone was on Discord, who
        added a task?" Cadence could only say the chat showed no reply.
        """
        await self._spoken_kept()
        here = self._conversation.conversation_id
        channels = self._links.group(self._home()) if self._links is not None else [here]
        if here not in channels:
            channels = [*channels, here]
        if len(channels) == 1:
            return await self._catchup.recent_lines(here)
        timed: list[tuple[float, str]] = []
        for conversation_id in channels:
            mark = "" if conversation_id == here else f"[{channel_of(conversation_id)}] "
            for at, line in await self._catchup.recent_timed(conversation_id):
                timed.append((at, mark + line))
        timed.sort(key=lambda item: item[0])
        return [line for _, line in timed[-30:]]

    async def _remember(self, member_id: int, said: str, answer: str) -> None:
        name = self._roster().get(member_id, "member")
        await self._catchup.remember(self._conversation.conversation_id, name, said, answer)

    async def _start_reflection(self, message: CoordinatorCommandMessage) -> None:
        """
        The week's reflection (reflection.py). It may call the model for the
        topics, so it runs in the background: the session must never wait.
        """
        if self._catchup is None:
            await self._notice(False, "Reflection is not available on this server.", message.request_id)
            return
        week = str(message.args.get("week", "")).strip()
        try:
            day = date.fromisoformat(week) if week else self._today()
        except ValueError:
            await self._notice(False, "Write the week as a day, YYYY-MM-DD.", message.request_id)
            return
        if self._reflecting is not None and not self._reflecting.done():
            await self._notice(False, "Cadence is already looking at this week.", message.request_id)
            return
        self._reflecting = asyncio.create_task(self._run_reflection(message, day))

    async def _run_reflection(self, message: CoordinatorCommandMessage, day: date) -> None:
        try:
            group = self._links.group(self._home()) if self._links is not None else [self._home()]
            result = await build_reflection(
                store=self._store_now(),
                group=group,
                monday=week_of(day),
                today=self._today(),
                read_channel=self._catchup.read,
                draft_topics=PlanWriter(self._writer).draft_topics,
            )
            await self._outbound.put(
                CoordinatorNoticeMessage(ok=True, text="", request_id=message.request_id, reflection=result)
            )
        except Exception:
            await self._fail(message.event, message.request_id)

    def _service(self) -> ProposalService:
        return ProposalService(self._store_now(), ttl_seconds=self._ttl)

    async def _send_state(self, request_id: str) -> None:
        state = (await self._store_now().load_state()).to_wire()
        state["names"] = self._names()
        # The Discord and Slack channels linked to this project (additive).
        state["channels"] = self._links.channels(self._home()) if self._links is not None else []
        await self._outbound.put(CoordinatorStateMessage(state=state, request_id=request_id))
        # Linked channels follow the same state (they did not ask: no request id).
        for peer in self._peers():
            await peer._outbound.put(CoordinatorStateMessage(state=state))

    async def _send_proposal(self, proposal: Proposal) -> None:
        wire = proposal.to_wire()
        wire["names"] = self._names()
        await self._outbound.put(CoordinatorProposalMessage(proposal=wire))
        for peer in self._peers():
            await peer._outbound.put(CoordinatorProposalMessage(proposal=wire))

    async def _activity(self, state: str, request_id: str) -> None:
        await self._outbound.put(CoordinatorActivityMessage(state=state, request_id=request_id))

    async def _notice(self, ok: bool, text: str, request_id: str, proposal: dict | None = None) -> None:
        await self._outbound.put(
            CoordinatorNoticeMessage(ok=ok, text=text, request_id=request_id, proposal=proposal)
        )


def _first_error(exc: ValidationError) -> str:
    """The first validation problem, in a form a student can read."""
    error = exc.errors()[0]
    field = ".".join(str(part) for part in error.get("loc", ()))
    return f"{field}: {error.get('msg', 'invalid')}"
