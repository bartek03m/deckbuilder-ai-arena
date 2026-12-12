"""Tests for copying the battle state: every field is copied and the copy is independent.

`clone_state` copies the state field by field for speed, so a new field of BattleState or
SideState that is not added there silently gets its default value in the copy. The tests
below compare every field, so such a field makes them fail.
"""

from __future__ import annotations

import dataclasses
import random
from collections.abc import Hashable
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from battle_strategies import Decks, battle_decks, reachable_state, snapshot
from salon.cards import CardDef, CardInstance, Color, Tab
from salon.engine.apply import apply
from salon.engine.rules import legal_actions
from salon.engine.state import BattleResult, BattleState, GameCard, RowCard, SideState

PROPERTY_SETTINGS = settings(deadline=None, max_examples=40)
MAX_STEPS = 60
EXTRA_UID = 999

seeds = st.integers(min_value=0, max_value=10_000)
step_counts = st.integers(min_value=0, max_value=MAX_STEPS)

RED_CARD = CardDef(
    id="test_red",
    name="Test Red",
    colors=(Color.RED,),
    cost=1,
    damage=2,
    shield=0,
    draw=0,
    rarity="common",
)


def _card(uid: int, tabs: tuple[Tab, ...] = ()) -> GameCard:
    """Return a red battle card with the given uid and tabs."""
    return GameCard(uid, CardInstance(RED_CARD, tabs))


def _side(first_uid: int, hp: int, max_hp: int, shield: int, energy: int) -> SideState:
    """Return a side with the given values and two cards in each of its deck, hand and discard."""
    return SideState(
        hp=hp,
        max_hp=max_hp,
        shield=shield,
        energy=energy,
        deck=[_card(first_uid), _card(first_uid + 1)],
        hand=[_card(first_uid + 2), _card(first_uid + 3)],
        discard=[_card(first_uid + 4), _card(first_uid + 5)],
    )


def sample_state() -> BattleState:
    """Return a state where every field differs from its default and the two sides differ.

    The values do not have to form a reachable battle. They only have to be told apart, so a
    field that the copy leaves at its default or takes from the other side shows up.
    """
    tab = Tab(Color.RED, 2)
    return BattleState(
        player=_side(0, hp=17, max_hp=50, shield=3, energy=2),
        enemy=_side(10, hp=9, max_hp=30, shield=5, energy=1),
        row=[RowCard(_card(20, (tab,)), paid=1, hand_index=2),
             RowCard(_card(21), paid=2, hand_index=4, connected=True, tab=tab)],
        round=12,
        rng=random.Random(7),
        player_turn=False,
        result=BattleResult.LOST,
    )


def _defaults(cls: type) -> dict[str, Any]:
    """Return the default value of every field of the dataclass `cls` that has one."""
    defaults: dict[str, Any] = {}
    for field in dataclasses.fields(cls):
        if field.default is not dataclasses.MISSING:
            defaults[field.name] = field.default
        elif field.default_factory is not dataclasses.MISSING:
            defaults[field.name] = field.default_factory()
    return defaults


def _assert_copied(name: str, value: Any, cloned: Any) -> None:
    """Assert that `cloned` holds the same data as `value` and shares nothing mutable with it.

    A value of any other type must be hashable. A mutable one, such as a dict or a set, needs its
    own branch here that checks the copy does not share it.
    """
    if isinstance(value, SideState):
        assert cloned is not value, name
        for field in dataclasses.fields(SideState):
            field_name = f"{name}.{field.name}"
            _assert_copied(field_name, getattr(value, field.name), getattr(cloned, field.name))
    elif isinstance(value, random.Random):
        assert cloned is not value, name
        assert cloned.getstate() == value.getstate(), name
    elif isinstance(value, list):
        assert cloned is not value, name
        assert cloned == value, name
    else:
        assert isinstance(value, Hashable), f"{name}: mutable type, add a branch to _assert_copied"
        assert cloned == value, name


def _assert_same_objects(cloned: list[Any], original: list[Any]) -> None:
    """Assert that two lists hold the very same objects in the same order."""
    for cloned_item, item in zip(cloned, original, strict=True):
        assert cloned_item is item


def _change_side(side: SideState) -> None:
    """Change every number and every zone of `side` in place."""
    side.hp += 1
    side.max_hp += 1
    side.shield += 1
    side.energy += 1
    side.deck.append(_card(EXTRA_UID))
    side.hand.append(_card(EXTRA_UID))
    side.discard.append(_card(EXTRA_UID))


def test_sample_state_differs_from_every_default() -> None:
    """Every field with a default has another value in the sample state, so a missed copy shows."""
    state = sample_state()
    for owner in (state, state.player, state.enemy):
        for name, default in _defaults(type(owner)).items():
            assert getattr(owner, name) != default, f"{type(owner).__name__}.{name}"


def test_clone_copies_every_field() -> None:
    """Every field of the state and of both sides has the same value in the copy."""
    original = sample_state()
    clone = original.clone_state()
    for field in dataclasses.fields(BattleState):
        _assert_copied(field.name, getattr(original, field.name), getattr(clone, field.name))


def test_clone_shares_row_entries_and_cards() -> None:
    """The copy has its own lists but shares the frozen row entries and cards."""
    original = sample_state()
    clone = original.clone_state()
    assert clone.row is not original.row
    _assert_same_objects(clone.row, original.row)
    for cloned_side, side in ((clone.player, original.player), (clone.enemy, original.enemy)):
        _assert_same_objects(cloned_side.deck, side.deck)
        _assert_same_objects(cloned_side.hand, side.hand)
        _assert_same_objects(cloned_side.discard, side.discard)


def test_row_card_is_frozen() -> None:
    """A row entry cannot change after it is created, so copies of the state can share it."""
    entry = RowCard(_card(1), paid=1, hand_index=0)
    with pytest.raises(dataclasses.FrozenInstanceError):
        entry.connected = True


@PROPERTY_SETTINGS
@given(battle=battle_decks(), seed=seeds, steps=step_counts)
def test_changing_the_clone_leaves_the_original(battle: Decks, seed: int, steps: int) -> None:
    """A copy whose lists, numbers and rng all change leaves the original as it was."""
    original = reachable_state(seed, battle, steps)
    expected = snapshot(original)
    clone = original.clone_state()

    _change_side(clone.player)
    _change_side(clone.enemy)
    clone.row.append(RowCard(_card(EXTRA_UID), paid=1, hand_index=0))
    clone.round += 1
    clone.player_turn = not clone.player_turn
    clone.result = BattleResult.WON
    clone.rng.random()

    assert snapshot(original) == expected


@PROPERTY_SETTINGS
@given(battle=battle_decks(), seed=seeds, steps=step_counts)
def test_clone_plays_on_like_the_original(battle: Decks, seed: int, steps: int) -> None:
    """Each legal action gives the same events and state on the copy as on the original."""
    original = reachable_state(seed, battle, steps)
    clone = original.clone_state()
    for action in legal_actions(original):
        original_after, original_events = apply(original, action)
        clone_after, clone_events = apply(clone, action)
        assert clone_events == original_events, action
        assert snapshot(clone_after) == snapshot(original_after), action
