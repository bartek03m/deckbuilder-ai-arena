import random
from collections import Counter

import pytest
from hypothesis import given, strategies as st

from salon.cards import Color, parse_cards, parse_deck
from salon.tab_generator import (
    BASIC_TAB_COLORS,
    TAB_VALUE_RANGES,
    TAB_COUNT_WEIGHTS,
    roll_tab_colors,
    roll_tab_count,
    roll_tab_value,
    roll_tabs,
)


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


@pytest.mark.parametrize("cost", [0, 1, 2])
@pytest.mark.parametrize("color", BASIC_TAB_COLORS)
def test_tab_value_stays_in_range(cost, color):
    low, high = TAB_VALUE_RANGES[cost][color]
    rng = random.Random(11)
    for _ in range(200):
        assert low <= roll_tab_value(rng, cost, color) <= high


@pytest.mark.parametrize("cost", [0, 1, 2])
@pytest.mark.parametrize("color", BASIC_TAB_COLORS)
def test_tab_value_hits_both_ends_of_range(cost, color):
    low, high = TAB_VALUE_RANGES[cost][color]
    rng = random.Random(3)
    values = {roll_tab_value(rng, cost, color) for _ in range(200)}
    assert values == set(range(low, high + 1))


def test_same_seed_gives_same_tab_values():
    rng_a = random.Random(99)
    rng_b = random.Random(99)
    values_a = [roll_tab_value(rng_a, 2, Color.RED) for _ in range(50)]
    values_b = [roll_tab_value(rng_b, 2, Color.RED) for _ in range(50)]
    assert values_a == values_b


TEST_CARDS = parse_cards({"cards": [
    {"id": "spark", "name": "Spark", "colors": ["red"], "cost": 0, "effects": {"damage": 2}, "rarity": "common"},
    {"id": "strike", "name": "Strike", "colors": ["red"], "cost": 1, "effects": {"damage": 5}, "rarity": "common"},
    {"id": "smash", "name": "Smash", "colors": ["red"], "cost": 2, "effects": {"damage": 9}, "rarity": "uncommon"},
    {"id": "joker", "name": "Joker", "colors": ["purple"], "cost": 2,
     "effects": {"damage": 4, "shield": 4, "draw": 1}, "rarity": "rare"},
    {"id": "storm", "name": "Storm", "colors": ["red", "blue"], "cost": 2, "effects": {"damage": 5, "draw": 1}, "rarity": "uncommon"},
]})


@pytest.mark.parametrize("card_id", ["spark", "strike", "smash", "storm"])
def test_same_seed_gives_same_tabs(card_id):
    card = TEST_CARDS[card_id]
    rng_a = random.Random(2026)
    rng_b = random.Random(2026)
    tabs_a = [roll_tabs(rng_a, card) for _ in range(50)]
    tabs_b = [roll_tabs(rng_b, card) for _ in range(50)]
    assert tabs_a == tabs_b


@pytest.mark.parametrize("card_id", ["spark", "strike", "smash", "storm"])
def test_rolled_tabs_pass_card_validation(card_id):
    card = TEST_CARDS[card_id]
    rng = random.Random(1)
    for _ in range(200):
        tabs = roll_tabs(rng, card)
        entry = {"card": card_id, "tabs": [{"color": t.color.value, "value": t.value} for t in tabs]}
        [instance] = parse_deck({"id": "test", "cards": [entry]}, TEST_CARDS)
        assert instance.tabs == tabs


def test_joker_tabs_are_not_rolled():
    with pytest.raises(ValueError):
        roll_tabs(random.Random(0), TEST_CARDS["joker"])


@pytest.mark.parametrize("card_id", ["spark", "strike", "smash", "storm"])
def test_tab_count_frequencies_match_weights(card_id):
    card = TEST_CARDS[card_id]
    rng = random.Random(10_000)
    rolls = 10_000
    counts = Counter(len(roll_tabs(rng, card)) for _ in range(rolls))
    weights = TAB_COUNT_WEIGHTS[card.cost]
    for tab_count, weight in enumerate(weights):
        expected = weight / sum(weights)
        actual = counts[tab_count] / rolls
        assert abs(actual - expected) <= 0.02


@given(seed=st.integers(), card_id=st.sampled_from(["spark", "strike", "smash", "storm"]))
def test_rolled_tabs_always_fit_the_table(seed, card_id):
    card = TEST_CARDS[card_id]
    tabs = roll_tabs(random.Random(seed), card)
    colors = [t.color for t in tabs]
    assert len(set(colors)) == len(colors)
    assert Color.RAINBOW not in colors
    for tab in tabs:
        low, high = TAB_VALUE_RANGES[card.cost][tab.color]
        assert low <= tab.value <= high
