"""Registry of automata that can be created by name.

The text mode, the arena and the tests use `create_automaton` to build an automaton
from a name given on the command line. A new automaton only needs one entry in `AUTOMATA`.
"""

from __future__ import annotations

from collections.abc import Callable

from salon.automata.cog import Cog
from salon.automata.custodian import Custodian
from salon.automata.interface import Automaton


AUTOMATA: dict[str, Callable[[int], Automaton]] = {"cog": Cog, "custodian": Custodian}


class UnknownAutomatonError(ValueError):
    """The requested automaton name is not in the registry."""


def create_automaton(name: str, seed: int) -> Automaton:
    """Create the automaton registered under `name`, seeded with `seed`."""
    key = name.strip().lower()
    if key not in AUTOMATA:
        available = ", ".join(sorted(AUTOMATA))
        raise UnknownAutomatonError(f"unknown automaton '{name}', available: {available}")
    return AUTOMATA[key](seed)
