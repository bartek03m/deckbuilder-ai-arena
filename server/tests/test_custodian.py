"""Tests for the Custodian greedy automaton."""

from dataclasses import replace

import pytest
from hypothesis import given, settings, strategies as st

from salon.automata.cog import Cog
from salon.automata.custodian import Custodian, _threat
from salon.automata.interface import CardView, EndTurn, Observation, PlayCard, SideView
from salon.cards import Color, Tab, load_deck
from salon.engine.apply import apply
from salon.engine.battle import MAX_HAND, create_battle
from salon.engine.observation import observe
from salon.engine.rules import legal_actions
from salon.engine.state import BattleResult


MAX_STEPS = 1000


def _side(hp: int = 50, shield: int = 0) -> SideView:
    return SideView(hp=hp, max_hp=50, shield=shield, energy=3, deck_count=5, discard_count=0)


def _empty_obs() -> Observation:
    return Observation(
        me=_side(),
        opponent=_side(),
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
    colors: tuple[Color, ...],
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
        cost=1,
        damage=damage,
        shield=shield,
        draw=draw,
        tabs=tabs,
    )


STRIKE = _card(1, (Color.RED,), damage=5)
BLOCK = _card(2, (Color.GREEN,), shield=4)
PLAY_STRIKE = PlayCard(card_uid=1, connect=False)
PLAY_BLOCK = PlayCard(card_uid=2, connect=False)
RED_BACKS = ((Color.RED,), (Color.RED,), (Color.RED,))


@given(st.integers())
def test_custodian_shields_first_against_red_backs(seed):
    obs = replace(_empty_obs(), hand=(STRIKE, BLOCK), opponent_hand=RED_BACKS)
    legal = [PLAY_STRIKE, PLAY_BLOCK, EndTurn()]
    assert Custodian(seed).choose_action(obs, legal) == PLAY_BLOCK


@given(st.integers())
def test_custodian_deals_damage_first_without_threat(seed):
    obs = replace(_empty_obs(), hand=(STRIKE, BLOCK))
    legal = [PLAY_STRIKE, PLAY_BLOCK, EndTurn()]
    assert Custodian(seed).choose_action(obs, legal) == PLAY_STRIKE


@given(st.integers())
def test_custodian_lethal_strike_beats_shield(seed):
    obs = replace(
        _empty_obs(),
        opponent=_side(hp=5),
        hand=(STRIKE, BLOCK),
        opponent_hand=RED_BACKS,
    )
    legal = [PLAY_STRIKE, PLAY_BLOCK, EndTurn()]
    assert Custodian(seed).choose_action(obs, legal) == PLAY_STRIKE


@given(st.integers())
def test_custodian_attacks_without_useful_play(seed):
    obs = replace(_empty_obs(), hand=(BLOCK,))
    legal = [PLAY_BLOCK, EndTurn()]
    assert Custodian(seed).choose_action(obs, legal) == EndTurn()


@given(st.integers())
def test_custodian_ends_turn_when_no_card_can_be_played(seed):
    assert Custodian(seed).choose_action(_empty_obs(), [EndTurn()]) == EndTurn()


@given(st.integers())
def test_custodian_prefers_card_that_leaves_a_chain(seed):
    chain_strike = _card(3, (Color.RED,), damage=5, tabs=(Tab(Color.GREEN, 3),))
    obs = replace(_empty_obs(), hand=(STRIKE, BLOCK, chain_strike))
    play_chain_strike = PlayCard(card_uid=3, connect=False)
    legal = [PLAY_STRIKE, PLAY_BLOCK, play_chain_strike, EndTurn()]
    assert Custodian(seed).choose_action(obs, legal) == play_chain_strike


@given(st.integers())
def test_custodian_same_seed_same_moves(seed):
    twin = _card(3, (Color.RED,), damage=5)
    obs = replace(_empty_obs(), hand=(STRIKE, twin))
    legal = [PLAY_STRIKE, PlayCard(card_uid=3, connect=False), EndTurn()]
    first, second = Custodian(seed), Custodian(seed)

    first_actions = [first.choose_action(obs, legal) for _ in range(20)]
    second_actions = [second.choose_action(obs, legal) for _ in range(20)]
    assert first_actions == second_actions


@given(st.integers())
@settings(max_examples=20, deadline=None)
def test_custodian_vs_cog_battle_ends(seed):
    deck = load_deck("starter")
    state = create_battle(seed, deck, deck)
    player, enemy = Custodian(seed), Cog(seed + 11)

    for _ in range(MAX_STEPS):
        if state.result != BattleResult.ONGOING:
            break
        bot = player if state.player_turn else enemy
        obs = observe(state, state.player_turn)
        action = bot.choose_action(obs, legal_actions(state))
        state, _ = apply(state, action)

    assert state.result != BattleResult.ONGOING


@pytest.mark.parametrize(
    ("backs", "expected"),
    [
        ((), 0),
        (((Color.GREEN,), (Color.BLUE,)), 0),
        (((Color.RED,),), 5),
        (((Color.PURPLE,),), 5),
        (((Color.RED, Color.BLUE),), 5),
        (((Color.RED,),) * 5, 15),
    ],
)
def test_threat_counts_red_and_purple_backs_up_to_three(backs, expected):
    obs = replace(_empty_obs(), opponent_hand=backs)
    assert _threat(obs) == expected


@given(st.integers())
def test_custodian_does_not_play_damage_into_full_shield(seed):
    weak_strike = _card(3, (Color.RED,), damage=2)
    obs = replace(_empty_obs(), opponent=_side(shield=10), hand=(weak_strike,))
    legal = [PlayCard(card_uid=3, connect=False), EndTurn()]
    assert Custodian(seed).choose_action(obs, legal) == EndTurn()


@pytest.mark.parametrize(("hp", "expected"), [(3, PLAY_STRIKE), (4, PLAY_BLOCK)])
def test_custodian_kill_counts_only_damage_through_shield(hp, expected):
    obs = replace(
        _empty_obs(),
        opponent=_side(hp=hp, shield=2),
        hand=(STRIKE, BLOCK),
        opponent_hand=RED_BACKS,
    )
    legal = [PLAY_STRIKE, PLAY_BLOCK, EndTurn()]
    assert Custodian(0).choose_action(obs, legal) == expected


@given(st.integers())
def test_custodian_scores_shield_against_what_the_row_already_has(seed):
    second_block = _card(3, (Color.GREEN,), shield=4)
    obs = replace(
        _empty_obs(),
        hand=(STRIKE, second_block),
        row=(BLOCK,),
        row_tabs=(None,),
        opponent_hand=((Color.RED,),),
    )
    legal = [PLAY_STRIKE, PlayCard(card_uid=3, connect=False), EndTurn()]
    assert Custodian(seed).choose_action(obs, legal) == PLAY_STRIKE


@given(st.integers())
def test_custodian_prefers_connecting_the_same_card(seed):
    green_tab_strike = _card(1, (Color.RED,), damage=5, tabs=(Tab(Color.GREEN, 3),))
    obs = replace(
        _empty_obs(),
        hand=(BLOCK,),
        row=(green_tab_strike,),
        row_tabs=(None,),
        opponent_hand=RED_BACKS,
    )
    connected = PlayCard(card_uid=2, connect=True)
    legal = [PLAY_BLOCK, connected, EndTurn()]
    assert Custodian(seed).choose_action(obs, legal) == connected


@given(st.integers())
def test_custodian_plays_card_only_for_the_chain_it_leaves(seed):
    red_tab_block = _card(3, (Color.GREEN,), shield=4, tabs=(Tab(Color.RED, 3),))
    obs = replace(_empty_obs(), hand=(red_tab_block, STRIKE))
    play_red_tab_block = PlayCard(card_uid=3, connect=False)
    # STRIKE is not in legal, so only the chain bonus can make the block worth playing
    legal = [play_red_tab_block, EndTurn()]
    assert Custodian(seed).choose_action(obs, legal) == play_red_tab_block


PONDER = _card(4, (Color.BLUE,), draw=2)
PLAY_PONDER = PlayCard(card_uid=4, connect=False)
FILLER = tuple(_card(10 + i, (Color.GREEN,)) for i in range(MAX_HAND - 1))


@pytest.mark.parametrize(
    ("hand", "expected"),
    [
        ((PONDER,), PLAY_PONDER),  # empty hand after the play: both cards fit
        ((PONDER, *FILLER), EndTurn()),  # full hand: the base draw already fills it
    ],
)
def test_custodian_values_draw_only_if_cards_fit_in_hand(hand, expected):
    obs = replace(_empty_obs(), hand=hand)
    # the filler cards are not in legal, so only the draw value decides
    legal = [PLAY_PONDER, EndTurn()]
    assert Custodian(0).choose_action(obs, legal) == expected


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ((), PLAY_PONDER),  # one free slot: the first extra card fits
        ((_card(5, (Color.BLUE,), draw=2),), EndTurn()),  # the row already fills that slot
    ],
)
def test_custodian_values_draw_against_what_the_row_already_draws(row, expected):
    hand = (PONDER, *FILLER[:3])
    obs = replace(_empty_obs(), hand=hand, row=row, row_tabs=(None,) * len(row))
    legal = [PLAY_PONDER, EndTurn()]
    assert Custodian(0).choose_action(obs, legal) == expected
