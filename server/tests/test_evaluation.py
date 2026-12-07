"""Tests for the observation helpers in salon.automata.evaluation."""

from dataclasses import replace

import pytest

from salon.automata.evaluation import (
    play_cost, play_effects, play_tab, row_effects, useful_draw)
from salon.automata.interface import CardView, Observation, PlayCard, SideView
from salon.cards import Color, Tab
from salon.engine.battle import MAX_HAND, TURN_DRAW


def _empty_obs() -> Observation:
    side = SideView(hp=50, max_hp=50, shield=0, energy=3, deck_count=5, discard_count=0)
    return Observation(
        me=side,
        opponent=side,
        hand=(),
        row=(),
        row_tabs=(),
        deck_list=(),
        discard=(),
        opponent_hand=(),
        opponent_deck_list=(),
        opponent_discard=(),
        round=1,
    )


def _card(
    uid: int,
    colors: tuple[Color, ...] = (Color.RED,),
    cost: int = 1,
    damage: int = 0,
    shield: int = 0,
    draw: int = 0,
    tabs: tuple[Tab, ...] = (),
) -> CardView:
    return CardView(
        uid=uid,
        def_id=f"card_{uid}",
        name=f"Card {uid}",
        colors=colors,
        cost=cost,
        damage=damage,
        shield=shield,
        draw=draw,
        tabs=tabs,
    )


def _obs_with(previous: CardView, card: CardView) -> Observation:
    """Observation with `previous` alone in the row and `card` in hand."""
    return replace(_empty_obs(), hand=(card,), row=(previous,), row_tabs=(None,))


STRIKE = _card(1, colors=(Color.RED,), damage=5, tabs=(Tab(Color.GREEN, 3),))
BLOCK = _card(2, colors=(Color.GREEN,), shield=4)


def test_play_tab_is_none_for_new_chain():
    obs = _obs_with(STRIKE, BLOCK)
    assert play_tab(obs, PlayCard(card_uid=2, connect=False)) is None


def test_play_tab_is_none_for_empty_row():
    obs = replace(_empty_obs(), hand=(BLOCK,))
    assert play_tab(obs, PlayCard(card_uid=2, connect=True)) is None


def test_play_tab_returns_matching_tab():
    obs = _obs_with(STRIKE, BLOCK)
    assert play_tab(obs, PlayCard(card_uid=2)) == Tab(Color.GREEN, 3)


def test_play_tab_two_color_card_uses_chosen_tab():
    previous = _card(1, tabs=(Tab(Color.RED, 2), Tab(Color.BLUE, 1)))
    card = _card(2, colors=(Color.RED, Color.BLUE))
    obs = _obs_with(previous, card)
    action = PlayCard(card_uid=2, tab_color=Color.BLUE)
    assert play_tab(obs, action) == Tab(Color.BLUE, 1)


def test_play_cost_is_full_without_connection():
    card = _card(2, colors=(Color.GREEN,), cost=2)
    obs = _obs_with(STRIKE, card)
    assert play_cost(obs, PlayCard(card_uid=2, connect=False)) == 2


def test_play_cost_is_one_lower_when_connected():
    card = _card(2, colors=(Color.GREEN,), cost=2)
    obs = _obs_with(STRIKE, card)
    assert play_cost(obs, PlayCard(card_uid=2)) == 1


def test_play_cost_never_below_zero():
    card = _card(2, colors=(Color.GREEN,), cost=0)
    obs = _obs_with(STRIKE, card)
    assert play_cost(obs, PlayCard(card_uid=2)) == 0


def test_play_cost_rejects_card_not_in_hand():
    with pytest.raises(ValueError):
        play_cost(_empty_obs(), PlayCard(card_uid=99, connect=False))


def test_play_effects_without_tab_are_card_effects():
    card = _card(2, damage=1, shield=2, draw=3)
    obs = _obs_with(STRIKE, card)
    assert play_effects(obs, PlayCard(card_uid=2, connect=False)) == (1, 2, 3)


@pytest.mark.parametrize(
    ("tab_color", "expected"),
    [
        (Color.RED, (5 + 3, 0, 0)),
        (Color.GREEN, (5, 3, 0)),
        (Color.BLUE, (5, 0, 3)),
    ],
)
def test_play_effects_add_tab_bonus_by_color(tab_color, expected):
    previous = _card(1, tabs=(Tab(tab_color, 3),))
    card = _card(2, colors=(tab_color,), damage=5)
    obs = _obs_with(previous, card)
    assert play_effects(obs, PlayCard(card_uid=2)) == expected


def test_row_effects_of_empty_row_are_zero():
    assert row_effects(_empty_obs()) == (0, 0, 0)


def test_row_effects_sum_cards_and_tabs():
    strike = _card(1, colors=(Color.RED,), damage=5, tabs=(Tab(Color.BLUE, 1),))
    ponder = _card(2, colors=(Color.BLUE,), draw=2, tabs=(Tab(Color.GREEN, 3),))
    block = _card(3, colors=(Color.GREEN,), shield=4)
    obs = replace(
        _empty_obs(),
        row=(strike, ponder, block),
        row_tabs=(None, Tab(Color.BLUE, 1), Tab(Color.GREEN, 3)),
    )
    assert row_effects(obs) == (5, 4 + 3, 2 + 1)


def test_play_tab_rejects_tab_color_without_matching_tab():
    obs = _obs_with(STRIKE, BLOCK)
    with pytest.raises(ValueError):
        play_tab(obs, PlayCard(card_uid=2, tab_color=Color.BLUE))


def test_row_effects_reject_row_tabs_of_other_length():
    obs = replace(_empty_obs(), row=(STRIKE, BLOCK), row_tabs=(None,))
    with pytest.raises(ValueError):
        row_effects(obs)


@pytest.mark.parametrize(
    ("hand_size", "draw", "expected"),
    [
        (MAX_HAND - TURN_DRAW - 2, 1, 1),  # everything fits
        (MAX_HAND - TURN_DRAW - 1, 2, 1),  # only part fits
        (MAX_HAND - TURN_DRAW, 2, 0),  # the base draw fills the hand exactly
        (MAX_HAND - 1, 2, 0),  # the base draw does not even fit
        (0, 0, 0),  # nothing extra to draw
    ],
)
def test_useful_draw_counts_only_cards_that_fit_in_hand(hand_size, draw, expected):
    assert useful_draw(hand_size, draw) == expected
