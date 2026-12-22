"""
The Group Coordinator's on/off switch and its few settings.

OFF by default. When off, run_server.py builds no coordinator at all and
MUCA-Server behaves exactly as before (tests/coordinator/test_coordinator_switch.py).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from .proposals import DEFAULT_TTL_SECONDS
from .writer import DEFAULT_WRITER_MODEL

ENABLED_ENV_VAR = "MUCA_COORDINATOR_ENABLED"
TTL_ENV_VAR = "MUCA_COORDINATOR_PROPOSAL_TTL_HOURS"
# Hours between two timed check-ins (checkin_timer.py); unset or 0 = only on command.
CHECKIN_ENV_VAR = "MUCA_COORDINATOR_CHECKIN_HOURS"
# The text model that drafts every card (writer.py); on Azure, the deployment name.
MODEL_ENV_VAR = "MUCA_COORDINATOR_MODEL"
# CS6 progress check-ins (progress.py): on with the coordinator unless set to
# off; the project's time zone, for the deadline convention and quiet hours.
PROGRESS_ENV_VAR = "MUCA_COORDINATOR_PROGRESS_CHECKINS"
# Web research (web_research.py): off unless switched on, because it sends a
# question outside. Its model (default: the coordinator's), its reasoning effort
# (default: medium; low was faster and got a price wrong, 21/12) and the most rounds for an ordinary / complex question.
RESEARCH_ENV_VAR = "MUCA_COORDINATOR_WEB_RESEARCH"
RESEARCH_MODEL_ENV_VAR = "MUCA_WEB_RESEARCH_MODEL"
RESEARCH_EFFORT_ENV_VAR = "MUCA_WEB_RESEARCH_EFFORT"
RESEARCH_ROUNDS_ENV_VAR = "MUCA_WEB_RESEARCH_ROUNDS"
RESEARCH_COMPLEX_ROUNDS_ENV_VAR = "MUCA_WEB_RESEARCH_COMPLEX_ROUNDS"
MAX_RESEARCH_ROUNDS = 5
TIMEZONE_ENV_VAR = "MUCA_COORDINATOR_TIMEZONE"
# The small model that corrects what was said in the call (spoken_text.py). Not
# set: the everyday summary model, if the server names one. "off": no correction.
SPOKEN_ENV_VAR = "MUCA_COORDINATOR_SPOKEN_MODEL"
SUMMARY_ENV_VAR = "MUCA_SUMMARY_MODEL"
TRUE_WORDS = frozenset({"1", "true", "yes", "on"})
FALSE_WORDS = frozenset({"0", "false", "no", "off"})


@dataclass(frozen=True, slots=True)
class CoordinatorSettings:
    enabled: bool = False
    proposal_ttl_seconds: float = DEFAULT_TTL_SECONDS
    checkin_interval_seconds: float = 0.0
    writer_model: str = DEFAULT_WRITER_MODEL
    progress_checkins: bool = True
    spoken_model: str = ""  # "" = spoken lines are kept as heard
    timezone: str = "Europe/Rome"
    web_research: bool = False
    research_model: str = DEFAULT_WRITER_MODEL
    research_effort: str = "medium"
    research_rounds: int = 3
    research_complex_rounds: int = 5

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "CoordinatorSettings":
        """Read the switch, the proposal lifetime and the check-in interval (hours) from the environment."""
        enabled = env.get(ENABLED_ENV_VAR, "").strip().lower() in TRUE_WORDS
        ttl_hours = env.get(TTL_ENV_VAR, "").strip()
        checkin_hours = env.get(CHECKIN_ENV_VAR, "").strip()
        writer_model = env.get(MODEL_ENV_VAR, "").strip() or DEFAULT_WRITER_MODEL
        return cls(
            writer_model=writer_model,
            web_research=enabled and env.get(RESEARCH_ENV_VAR, "").strip().lower() in TRUE_WORDS,
            research_model=env.get(RESEARCH_MODEL_ENV_VAR, "").strip() or writer_model,
            research_effort=env.get(RESEARCH_EFFORT_ENV_VAR, "").strip() or "medium",
            research_rounds=_rounds(env.get(RESEARCH_ROUNDS_ENV_VAR, ""), 3),
            research_complex_rounds=_rounds(env.get(RESEARCH_COMPLEX_ROUNDS_ENV_VAR, ""), 5),
            progress_checkins=env.get(PROGRESS_ENV_VAR, "").strip().lower() not in FALSE_WORDS,
            spoken_model=_spoken_model(env),
            timezone=env.get(TIMEZONE_ENV_VAR, "").strip() or "Europe/Rome",
            checkin_interval_seconds=max(0.0, float(checkin_hours) * 3600) if checkin_hours else 0.0,
            enabled=enabled,
            proposal_ttl_seconds=(
                float(ttl_hours) * 3600 if ttl_hours else DEFAULT_TTL_SECONDS
            ),
        )


def _spoken_model(env: Mapping[str, str]) -> str:
    model = env.get(SPOKEN_ENV_VAR, "").strip() or env.get(SUMMARY_ENV_VAR, "").strip()
    return "" if model.lower() in FALSE_WORDS else model


def _rounds(value: str, default: int) -> int:
    """A number of rounds between 1 and MAX_RESEARCH_ROUNDS."""
    return min(max(int(value), 1), MAX_RESEARCH_ROUNDS) if value.strip() else default
