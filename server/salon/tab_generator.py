"""Random tabs generator for reward and shop cards, drawn from one tunable table."""
from __future__ import annotations

import random

from salon.cards import MAX_TABS, MAX_TABS_FREE_CARD, CardDef, Color, Tab

TAB_COUNT_WEIGHTS = {
    0: (25, 75, 0),
    1: (25, 60, 15),
    2: (25, 60, 15),
}
BASIC_TAB_COLORS = (Color.RED, Color.GREEN, Color.BLUE)


def roll_tab_count(rng: random.Random, cost: int) -> int:
    """Draw how many tabs a card of this cost gets."""
    weights = TAB_COUNT_WEIGHTS[cost]
    return rng.choices(range(MAX_TABS + 1), weights=weights)[0]


def roll_tab_colors(rng: random.Random, count: int) -> list[Color]:
    """Draw `count` different tab colors."""
    return rng.sample(BASIC_TAB_COLORS, count)