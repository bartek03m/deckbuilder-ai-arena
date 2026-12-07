"""Hypothesis property tests for the battle engine: apply, legal_actions and end of turn."""

from __future__ import annotations

from collections.abc import Iterator

from hypothesis import given, settings
from hypothesis import strategies as st

from battle_strategies import (
    Decks,
    Step,
    battle_decks,
    expected_legal,
    play_randomly,
    snapshot,
    uids,
)
from salon.automata.interface import EndTurn
from salon.cards import Color
from salon.engine.apply import apply
from salon.engine.battle import MAX_HAND, TURN_DRAW, TURN_ENERGY, create_battle
from salon.engine.events import CardsDrawn
from salon.engine.rules import legal_actions
from salon.engine.state import BattleResult, BattleState, SideState

STEPS = 80
PROPERTY_SETTINGS = settings(deadline=None, max_examples=40)

seeds = st.integers(min_value=0, max_value=10_000)
start_hps = st.integers(min_value=5, max_value=40)

MAX_SUDDEN_DEATH_HP = 60
LAST_SUDDEN_DEATH_ROUND = 17  # 2 + 4 + ... + 16 = 72 >= 60
SUDDEN_DEATH_STEPS = 2000  # enough actions for 17 full rounds


def walk(battle: Decks, seed: int, hp: int, prefer_plays: bool = False) -> Iterator[Step]:
    """Start a battle with `hp` on both sides and play random legal actions in it."""
    state = create_battle(seed, battle[0], battle[1], player_hp=hp, enemy_hp=hp)
    return play_randomly(state, seed, STEPS, prefer_plays)


def side_cards(state: BattleState, for_player: bool) -> list[int]:
    """Return the uids in deck, hand, discard and (on its turn) the row of one side."""
    side = state.player if for_player else state.enemy
    cards = list(uids(side.deck)) + list(uids(side.hand)) + list(uids(side.discard))
    if state.player_turn == for_player:
        cards.extend(entry.card.uid for entry in state.row)
    return cards


def mover_sides(before: BattleState, after: BattleState) -> tuple[SideState, SideState]:
    """Return the side that just ended its turn, before and after the EndTurn."""
    if before.player_turn:
        return before.player, after.player
    return before.enemy, after.enemy


def expected_draw(before: BattleState) -> int:
    """Return how many cards EndTurn draws for the side on turn in `before`."""
    wanted = TURN_DRAW
    for entry in before.row:
        wanted += entry.card.instance.card.draw
        if entry.tab is not None and entry.tab.color == Color.BLUE:
            wanted += entry.tab.value
    side = before.active_side
    room = MAX_HAND - len(side.hand)
    available = len(side.deck) + len(side.discard)
    return min(wanted, room, available)


@PROPERTY_SETTINGS
@given(battle=battle_decks(), seed=seeds, hp=start_hps)
def test_apply_does_not_change_its_input(battle: Decks, seed: int, hp: int) -> None:
    """Apply leaves the given state, its rng state included, exactly as it was."""
    state = create_battle(seed, battle[0], battle[1], player_hp=hp, enemy_hp=hp)
    expected = snapshot(state)
    for before, action, after, _ in play_randomly(state, seed, STEPS):
        assert snapshot(before) == expected, action
        expected = snapshot(after)


@PROPERTY_SETTINGS
@given(battle=battle_decks(), seed=seeds, hp=start_hps)
def test_same_seed_and_choices_give_the_same_battle(battle: Decks, seed: int, hp: int) -> None:
    """Replaying the same actions on a battle with the same seed gives the same events and end."""
    state = create_battle(seed, battle[0], battle[1], player_hp=hp, enemy_hp=hp)
    actions = []
    events = []
    for _, action, after, step_events in play_randomly(state, seed, STEPS):
        actions.append(action)
        events.extend(step_events)
        state = after

    replayed = create_battle(seed, battle[0], battle[1], player_hp=hp, enemy_hp=hp)
    replayed_events = []
    for action in actions:
        replayed, step_events = apply(replayed, action)
        replayed_events.extend(step_events)

    assert replayed_events == events
    assert snapshot(replayed) == snapshot(state)


@PROPERTY_SETTINGS
@given(battle=battle_decks(), seed=seeds, hp=start_hps)
def test_state_invariants_hold_after_every_action(battle: Decks, seed: int, hp: int) -> None:
    """Each side keeps its cards, values stay in bounds, hp never rises and the result fits hp."""
    start = create_battle(seed, battle[0], battle[1], player_hp=hp, enemy_hp=hp)
    own_cards = {True: set(side_cards(start, True)), False: set(side_cards(start, False))}

    for before, _, after, _ in walk(battle, seed, hp):
        for for_player in (True, False):
            cards = side_cards(after, for_player)
            assert len(cards) == len(set(cards))
            assert set(cards) == own_cards[for_player]
        for old, new in ((before.player, after.player), (before.enemy, after.enemy)):
            assert len(new.hand) <= MAX_HAND
            assert new.energy >= 0
            assert 0 <= new.hp <= new.max_hp
            assert new.hp <= old.hp
            assert new.max_hp == old.max_hp
        both_alive = after.player.hp > 0 and after.enemy.hp > 0
        assert (after.result == BattleResult.ONGOING) == both_alive
        assert (after.result == BattleResult.WON) == (after.enemy.hp == 0)
        assert (after.result == BattleResult.LOST) == (after.player.hp == 0)


@PROPERTY_SETTINGS
@given(battle=battle_decks(), seed=seeds, hp=start_hps)
def test_legal_actions_follow_the_play_rules(battle: Decks, seed: int, hp: int) -> None:
    """Legal actions are empty only once the battle ended, else exactly what the rules allow."""
    for _, _, after, _ in walk(battle, seed, hp):
        legal = legal_actions(after)
        if after.result != BattleResult.ONGOING:
            assert legal == []
            continue
        side = after.active_side
        hand = []
        for card in side.hand:
            hand.append((card.uid, card.instance.card.colors, card.instance.card.cost))
        previous_tabs = None
        if after.row:
            previous_tabs = after.row[-1].card.instance.tabs
        assert len(legal) == len(set(legal))
        assert set(legal) == expected_legal(hand, previous_tabs, side.energy)


@PROPERTY_SETTINGS
@given(battle=battle_decks(), seed=seeds, hp=start_hps)
def test_end_turn_passes_the_turn(battle: Decks, seed: int, hp: int) -> None:
    """EndTurn clears the row into the mover's discard, switches sides and resets the new side."""
    for before, action, after, _ in walk(battle, seed, hp):
        if action != EndTurn() or after.result != BattleResult.ONGOING:
            continue
        row_uids = {entry.card.uid for entry in before.row}
        _, mover = mover_sides(before, after)
        expected_round = before.round
        if after.player_turn:
            expected_round += 1

        assert after.row == []
        assert after.player_turn != before.player_turn
        assert after.round == expected_round
        assert after.active_side.shield == 0
        assert after.active_side.energy == TURN_ENERGY
        assert row_uids <= set(uids(mover.discard))
        assert row_uids.isdisjoint(uids(mover.hand))


@PROPERTY_SETTINGS
@given(battle=battle_decks(), seed=seeds, hp=start_hps, prefer_plays=st.booleans())
def test_end_turn_draws_the_expected_number_of_cards(
    battle: Decks,
    seed: int,
    hp: int,
    prefer_plays: bool,
) -> None:
    """EndTurn draws 3 plus draw effects and blue tabs, capped by hand room and cards left."""
    for before, action, after, events in walk(battle, seed, hp, prefer_plays):
        if action != EndTurn() or after.result != BattleResult.ONGOING:
            continue
        old_mover, new_mover = mover_sides(before, after)
        drawn = 0
        for event in events:
            if isinstance(event, CardsDrawn):
                drawn += event.count

        assert drawn == expected_draw(before)
        assert len(new_mover.hand) == len(old_mover.hand) + drawn


@PROPERTY_SETTINGS
@given(seeds, battle_decks(), st.integers(min_value=1, max_value=MAX_SUDDEN_DEATH_HP))
def test_every_battle_ends_by_round_17(seed: int, battle: Decks, hp: int) -> None:
    """With HP up to 60 sudden death ends every battle by round 17 at the latest."""
    state = create_battle(seed, battle[0], battle[1], player_hp=hp, enemy_hp=hp)
    for _, _, after, _ in play_randomly(state, seed, SUDDEN_DEATH_STEPS):
        state = after
    assert state.result != BattleResult.ONGOING
    assert state.round <= LAST_SUDDEN_DEATH_ROUND
