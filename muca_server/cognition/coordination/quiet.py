"""
R13: a member asked Cadence to be quiet ("stai zitta un attimo", "stop
interrupting"), or told it that it may speak again.

Kept in code, not left to a prompt: for QUIET_SECONDS nothing unasked is
posted (cards, ideas, open facts, check-ins). Cadence still answers whoever
calls it. Read only from messages addressed to Cadence: "basta così" between
two members is theirs.
"""

from __future__ import annotations

import re

QUIET_SECONDS = 2 * 3600
QUIET_MARK = "quiet"
MAX_WORDS = 14  # a request to be quiet is short; a long message only mentions it

_QUIET = re.compile(
    r"\b(?:zitt[oaie]|silenzio|smettila|"
    r"non (?:interven\w+|interromp\w+|intrometter\w+|disturb\w+|scrivere (?:pi[uù]|se non))|"
    r"(?:basta|smetti(?:la)?|evita) (?:con |di |coi |con i |con le )?(?:interven\w+|interr\w+|messaggi\w*|propost\w+|consigli|idee|suggeriment\w+|scrivere|disturbare)|"
    r"lasciaci (?:in pace|lavorare|parlare|stare)|(?:parla|scrivi|rispondi) solo (?:se|quando)|"
    r"shut up|(?:be|stay|keep) (?:quiet|silent)|leave us (?:alone|be)|hush|"
    r"(?:stop|quit) (?:interrupting|interfering|jumping in|stepping in|butting in|suggesting|posting|messaging)|"
    r"don'?t (?:interrupt|interfere|jump in|step in|butt in|disturb)|(?:speak|talk|write|answer) only (?:if|when))(?!\w)",
    re.IGNORECASE,
)
_RESUME = re.compile(
    r"\b(?:puoi (?:(?:tornare|ricominciare|riprendere) (?:a|ad) )?(?:interven\w+|parlare|scrivere|proporre)|"
    r"(?:torna|ricomincia|riprendi) (?:pure )?(?:a|ad) (?:interven\w+|parlare|scrivere|proporre)|riprendi pure|intervieni pure|"
    r"you can (?:speak|talk|step in|jump in|suggest)(?: again)?|(?:speak|talk) again|step in again)\b",
    re.IGNORECASE,
)

_NEGATED = re.compile(r"\b(?:non|don'?t|not|can'?t)\b", re.IGNORECASE)


def quiet_request(text: str) -> bool | None:
    """True: be quiet; False: speak again; None: neither. `text` is a message addressed to Cadence."""
    if len(text.split()) > MAX_WORDS or "?" in text:
        return None
    if _RESUME.search(text):
        return _NEGATED.search(text) is not None
    return True if _QUIET.search(text) else None


# "stai zitta" has none of the everyday words wording.italian looks for.
_ITALIAN = re.compile(r"\b(?:zitt[oaie]|silenzio|smettila|basta|evita|lasciaci|solo|puoi|torna|ricomincia|riprendi|intervieni)\b", re.IGNORECASE)


def quiet_reply(quiet: bool, language: str, asked: str) -> str:
    """
    What Cadence says when the model has no words for it. Asked to be quiet, it
    tends to answer with nothing: three times out of four on 22/12 the member read
    "The coordinator is not available right now", though the quiet had begun.
    """
    it = language == "it" or (language != "en" and _ITALIAN.search(asked) is not None)
    if quiet:
        return "Va bene, vi lascio parlare. Se vi servo, chiamatemi per nome." if it else "OK, I'll stay quiet. Call me by name if you need me."
    return "Eccomi, torno a intervenire quando serve." if it else "I'm back: I'll step in when it helps."
