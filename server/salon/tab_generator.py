"""Random tabs generator for reward and shop cards, drawn from one tunable table."""
from __future__ import annotations

import random

from salon.cards import MAX_TABS, CardDef, Color, Tab

TAB_COUNT_WEIGHTS = {
    0: (25, 75, 0),
    1: (25, 60, 15),
    2: (25, 60, 15),
}
BASIC_TAB_COLORS = (Color.RED, Color.GREEN, Color.BLUE)
TAB_VALUE_RANGES = {
    0: {Color.RED: (0, 1), Color.GREEN: (0, 1), Color.BLUE: (0, 1)},
    1: {Color.RED: (2, 3), Color.GREEN: (2, 3), Color.BLUE: (1, 1)},
    2: {Color.RED: (3, 4), Color.GREEN: (3, 4), Color.BLUE: (1, 2)},
}


def roll_tab_count(rng: random.Random, cost: int) -> int:
    """Draw how many tabs a card of this cost gets."""
    weights = TAB_COUNT_WEIGHTS[cost]
    return rng.choices(range(MAX_TABS + 1), weights=weights)[0]


def roll_tab_colors(rng: random.Random, count: int) -> list[Color]:
    """Draw `count` different tab colors."""
    return rng.sample(BASIC_TAB_COLORS, count)


def roll_tab_value(rng: random.Random, cost: int, color: Color) -> int:
    """Draw a tab value from the range for this cost and color."""
    low, high = TAB_VALUE_RANGES[cost][color]
    return rng.randint(low, high)


def roll_tabs(rng: random.Random, card: CardDef) -> tuple[Tab, ...]:
    """Draw random tabs for a reward or shop card."""
    if card.is_joker:
        raise ValueError("Joker has a fixed tab")
    count = roll_tab_count(rng, card.cost)
    colors = roll_tab_colors(rng, count)
    tabs = []
    for color in colors:
        value = roll_tab_value(rng, card.cost, color)
        tabs.append(Tab(color, value))
    return tuple(tabs)
