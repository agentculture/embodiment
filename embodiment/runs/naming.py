"""How a run and a question are named to the model, and how a name it gives back is read
(D5; the live test of 2026-12-13).

The model is shown a run's id as one labelled token, ``(run_id: <id>)``, and never the
arrival's own id form (``run:<id>:<cursor>``), which it once turned into ``run-<id>``. A
name it gives back is resolved forgivingly but never by guessing between runs: an exact
match first; otherwise the one known id the text contains; two or none is "unknown", and
the caller lists the ids it knows so the model can try again. Pure; never raises.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

#: The one form a run's id is shown in; the model copies the id inside.
RUN_ID_FORM = "(run_id: {run_id})"


def run_token(run_id: object) -> str:
    """A run's id as the model is shown it."""
    return RUN_ID_FORM.format(run_id=run_id)


@dataclass(frozen=True)
class Resolved:
    """What a given name came to: the known id it names, or ``None`` (unknown, or more
    than one known id in it)."""

    value: Optional[str]
    ambiguous: bool = False


def resolve(given: object, known: Iterable[str]) -> Resolved:
    """The known id *given* names: exact, else the only known id it contains."""
    ids = [k for k in dict.fromkeys(known) if k]
    text = given.strip() if isinstance(given, str) else ""
    if not text:
        return Resolved(None)
    if text in ids:
        return Resolved(text)
    inside = [k for k in ids if k in text]
    if len(inside) == 1:
        return Resolved(inside[0])
    return Resolved(None, ambiguous=len(inside) > 1)
