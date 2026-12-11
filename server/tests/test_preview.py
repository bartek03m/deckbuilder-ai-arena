"""Play options, row preview and hidden enemy draws sent to the client."""

import random

from hypothesis import given, settings, strategies as st

from salon_proto import game_pb2 as pb

from salon.automata.interface import EndTurn, PlayCard
from salon.cards import load_deck
from salon.engine.apply import apply
from salon.engine.battle import MAX_HAND, create_battle
from salon.engine.events import CardsDrawn, Damage, ShieldChanged, TabActivated
from salon.engine.rules import legal_actions
from salon.engine.state import BattleResult, DamageSource
from salon.grpc_server import convert

MAX_STEPS = 400


def _battle(seed):
    deck = load_deck("starter")
    return create_battle(seed, deck, deck)


def _random_states(seed):
    """Play a random game and yield every state before a move, with the move chosen there."""
    rng = random.Random(seed)
    state = _battle(seed)
    for _ in range(MAX_STEPS):
        actions = legal_actions(state)
        if not actions:
            return
        action = rng.choice(actions)
        yield state, action
        state, _ = apply(state, action)


@given(st.integers(min_value=0, max_value=10_000))
@settings(max_examples=30, deadline=None)
def test_every_play_option_is_legal_and_matches_apply(seed):
    for state, _ in _random_states(seed):
        options = convert.state_to_proto(state).play_options
        if not state.player_turn:
            assert len(options) == 0
            continue
        plays = [a for a in legal_actions(state) if isinstance(a, PlayCard)]
        assert len(options) == len(plays)
        for option, action in zip(options, plays):
            assert (option.card_uid, option.connect) == (action.card_uid, action.connect)
            new, events = apply(state, action)
            assert state.player.energy - new.player.energy == option.cost
            tabs = [e.tab for e in events if isinstance(e, TabActivated)]
            if option.connect:
                assert len(tabs) == 1                   # exactly one tab activated
                assert convert.color_to_proto(tabs[0].color) == option.tab_color
                assert tabs[0].value == option.tab_value
            else:
                assert tabs == []
                assert option.tab_color == pb.COLOR_UNSPECIFIED


@given(st.integers(min_value=0, max_value=10_000))
@settings(max_examples=30, deadline=None)
def test_row_preview_matches_the_attack(seed):
    for state, action in _random_states(seed):
        if action != EndTurn():
            continue
        preview = convert.state_to_proto(state).row_preview
        side = state.active_side
        new, events = apply(state, action)

        attack = [e for e in events if isinstance(e, Damage) and e.source == DamageSource.ATTACK]
        assert [e.amount for e in attack] == ([preview.damage] if preview.damage > 0 else [])
        if new.result != BattleResult.ONGOING and attack and attack[0].hp == 0:
            continue  # the battle ended before shield and draw

        player = state.player_turn
        gained = [e.value for e in events if isinstance(e, ShieldChanged) and e.player == player]
        if preview.shield > 0:
            assert gained[0] == side.shield + preview.shield

        drawn = sum(e.count for e in events if isinstance(e, CardsDrawn))
        room = MAX_HAND - len(side.hand)
        available = len(side.deck) + len(side.discard)
        assert drawn == min(preview.draw, room, available)


def test_enemy_draws_arrive_only_as_card_backs():
    state = _battle(1)
    state, _ = apply(state, EndTurn())          # the automaton's turn
    _, events = apply(state, EndTurn())         # the automaton attacks and draws
    drawn = next(e for e in events if isinstance(e, CardsDrawn))
    assert drawn.player is False and drawn.cards  # the engine knows the cards

    msg = convert.event_to_proto(drawn).cards_drawn
    assert len(msg.cards) == 0
    assert len(msg.backs) == drawn.count
    assert [list(b.colors) for b in msg.backs] == [
        [convert.color_to_proto(c) for c in card.instance.card.colors] for card in drawn.cards]


def test_player_draws_arrive_as_full_cards():
    state = _battle(1)
    _, events = apply(state, EndTurn())
    drawn = next(e for e in events if isinstance(e, CardsDrawn))
    msg = convert.event_to_proto(drawn).cards_drawn
    assert [c.uid for c in msg.cards] == [c.uid for c in drawn.cards]
    assert len(msg.backs) == 0


def test_enemy_hand_has_card_colors_in_hand_order():
    state = _battle(3)
    backs = convert.state_to_proto(state).enemy_hand
    assert [list(b.colors) for b in backs] == [
        [convert.color_to_proto(c) for c in card.instance.card.colors] for card in state.enemy.hand]