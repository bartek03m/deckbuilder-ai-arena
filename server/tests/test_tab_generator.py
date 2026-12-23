import random

import pytest

from salon.cards import Color
from salon.tab_generator import BASIC_TAB_COLORS, roll_tab_colors, roll_tab_count


@pytest.mark.parametrize("cost", [0, 1, 2])
def test_same_seed_gives_same_tab_counts(cost):
    rng_a = random.Random(123)
    rng_b = random.Random(123)
    counts_a = [roll_tab_count(rng_a, cost) for _ in range(50)]
    counts_b = [roll_tab_count(rng_b, cost) for _ in range(50)]
    assert counts_a == counts_b


def test_free_card_never_gets_two_tabs():
    rng = random.Random(7)
    counts = {roll_tab_count(rng, 0) for _ in range(1000)}
    assert counts <= {0, 1}


@pytest.mark.parametrize("count", [0, 1, 2])
def test_tab_colors_are_different_and_basic(count):
    rng = random.Random(5)
    for _ in range(100):
        colors = roll_tab_colors(rng, count)
        assert len(colors) == count
        assert len(set(colors)) == count
        assert all(c in BASIC_TAB_COLORS for c in colors)
        assert Color.RAINBOW not in colors


def test_same_seed_gives_same_tab_colors():
    rng_a = random.Random(42)
    rng_b = random.Random(42)
    colors_a = [roll_tab_colors(rng_a, 2) for _ in range(50)]
    colors_b = [roll_tab_colors(rng_b, 2) for _ in range(50)]
    assert colors_a == colors_b