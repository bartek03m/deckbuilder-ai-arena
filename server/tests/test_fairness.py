"""Tests that automata cannot cheat: they see only the Observation and may play only legal actions.

Cog picks only from `legal`, so the invariance tests pass trivially for it. They matter for the
automata that read the observation (Custodian, Hammer, Oracle, Mirror), which join through
`registry.AUTOMATA` and are covered here automatically.
"""

from __future__ import annotations

import ast
import dataclasses
import random
from pathlib import Path

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from battle_strategies import (
    Decks,
    battle_decks,
    expected_legal,
    reachable_state,
    snapshot,
    uids,
)
from salon import automata as automata_package
from salon.automata.interface import Action, Automaton, EndTurn, Observation, PlayCard
from salon.automata.registry import AUTOMATA
from salon.cards import CardDef, CardInstance, Color, Tab
from salon.engine.apply import apply
from salon.engine.battle import create_battle
from salon.engine.observation import observe
from salon.engine.rules import legal_actions
from salon.engine.state import BattleResult, BattleState, GameCard, RowCard, SideState
from salon.engine.turn import automaton_turn


PROPERTY_SETTINGS = settings(deadline=None, max_examples=40)
MAX_STEPS = 40

FORBIDDEN_TYPES = (
    BattleState,
    SideState,
    GameCard,
    CardInstance,
    CardDef,
    RowCard,
    random.Random,
    list,
    dict,
    set,
)
FORBIDDEN_IMPORTS = (
    "salon.engine.observation",
    "salon.grpc_server",
    "salon.text_mode",
    "salon_proto",
)
AUTOMATA_PACKAGE = "salon.automata"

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
HEAVY_CARD = CardDef(
    id="test_heavy",
    name="Test Heavy",
    colors=(Color.RED,),
    cost=2,
    damage=4,
    shield=0,
    draw=0,
    rarity="common",
)
BLUE_CARD = CardDef(
    id="test_blue",
    name="Test Blue",
    colors=(Color.BLUE,),
    cost=1,
    damage=0,
    shield=0,
    draw=1,
    rarity="common",
)
DUAL_CARD = CardDef(
    id="test_dual",
    name="Test Dual",
    colors=(Color.RED, Color.GREEN),
    cost=1,
    damage=1,
    shield=1,
    draw=0,
    rarity="common",
)
HEAVY_UID, BLUE_UID, DUAL_UID = 100, 101, 102
DECK_UID, DISCARD_UID, OPPONENT_UID, ROW_UID = 103, 104, 105, 106

seeds = st.integers(min_value=0, max_value=10_000)
step_counts = st.integers(min_value=0, max_value=MAX_STEPS)


class RecordingAutomaton:
    """Automaton wrapper that records every action the wrapped automaton chooses."""

    def __init__(self, inner: Automaton) -> None:
        """Wrap `inner` and start with no recorded actions."""
        self.inner = inner
        self.name = inner.name
        self.actions: list[Action] = []

    def choose_action(self, obs: Observation, legal: list[Action]) -> Action:
        """Delegate to the wrapped automaton and record its choice."""
        action = self.inner.choose_action(obs, legal)
        self.actions.append(action)
        return action


class FixedAutomaton:
    """Automaton that always returns the same action, legal or not."""

    name = "Fixed"

    def __init__(self, action: Action) -> None:
        """Remember the action to return."""
        self.action = action

    def choose_action(self, obs: Observation, legal: list[Action]) -> Action:
        """Return the fixed action and ignore `legal`."""
        return self.action


def _reorder(cards: list[GameCard], rng: random.Random) -> None:
    """Shuffle `cards` in place so that the order changes whenever it can."""
    original = list(cards)
    rng.shuffle(cards)
    if len(cards) >= 2 and cards == original:
        cards[0], cards[1] = cards[1], cards[0]


def _swap_same_colored(side: SideState, rng: random.Random) -> None:
    """Swap every hand card that has a deck card of the same colors with one of those."""
    for index, hand_card in enumerate(side.hand):
        colors = hand_card.instance.card.colors
        candidates = []
        for position, deck_card in enumerate(side.deck):
            if deck_card.instance.card.colors == colors:
                candidates.append(position)
        if not candidates:
            continue
        position = rng.choice(candidates)
        side.hand[index], side.deck[position] = side.deck[position], side.hand[index]


def perturb_hidden(state: BattleState, rng: random.Random, for_player: bool) -> BattleState:
    """Return a copy of `state` that differs only in what the side `for_player` cannot see.

    Hidden are the order of both decks, which same-colored opponent cards are in its hand
    rather than its deck, and the battle rng.
    """
    perturbed = state.clone_state()
    opponent = perturbed.enemy if for_player else perturbed.player
    _swap_same_colored(opponent, rng)
    _reorder(perturbed.player.deck, rng)
    _reorder(perturbed.enemy.deck, rng)
    perturbed.rng = random.Random(rng.getrandbits(64))
    return perturbed


def _hidden_cards(state: BattleState) -> tuple:
    """Return the order of both decks and the content of both hands."""
    return (
        uids(state.player.deck),
        uids(state.enemy.deck),
        set(uids(state.player.hand)),
        set(uids(state.enemy.hand)),
    )


def _forbidden_parts(value: object) -> list[str]:
    """Return the type names of engine objects or mutable containers found inside `value`."""
    if isinstance(value, FORBIDDEN_TYPES):
        return [type(value).__name__]
    children: list[object] = []
    if isinstance(value, tuple):
        children = list(value)
    elif dataclasses.is_dataclass(value):
        for field in dataclasses.fields(value):
            children.append(getattr(value, field.name))
    found = []
    for child in children:
        found.extend(_forbidden_parts(child))
    return found


def _has_same_colored_pair(side: SideState) -> bool:
    """Return True when some hand card has a deck card of the same colors."""
    deck_colors = {card.instance.card.colors for card in side.deck}
    for hand_card in side.hand:
        if hand_card.instance.card.colors in deck_colors:
            return True
    return False


def _ongoing_state_on_turn(battle: Decks, seed: int, steps: int, for_player: bool) -> BattleState:
    """Return a reachable ongoing state where the side `for_player` is on turn."""
    state = reachable_state(seed, battle, steps)
    assume(state.result == BattleResult.ONGOING)
    if state.player_turn != for_player:
        state, _ = apply(state, EndTurn())
    assume(state.result == BattleResult.ONGOING)
    return state


@PROPERTY_SETTINGS
@given(battle=battle_decks(), seed=seeds, steps=step_counts, perturb_seed=seeds)
def test_observation_ignores_hidden_information(
    battle: Decks,
    seed: int,
    steps: int,
    perturb_seed: int,
) -> None:
    """Changing deck order, same-colored opponent cards or the rng never changes observe()."""
    state = reachable_state(seed, battle, steps)
    for for_player in (True, False):
        perturbed = perturb_hidden(state, random.Random(perturb_seed), for_player)
        can_reorder = len(state.player.deck) >= 2 or len(state.enemy.deck) >= 2
        opponent = state.enemy if for_player else state.player
        perturbed_opponent = perturbed.enemy if for_player else perturbed.player

        assert perturbed.rng.getstate() != state.rng.getstate()
        if can_reorder:
            assert _hidden_cards(perturbed) != _hidden_cards(state)
        if _has_same_colored_pair(opponent):
            assert set(uids(perturbed_opponent.hand)) != set(uids(opponent.hand))
        assert observe(perturbed, for_player) == observe(state, for_player)


@pytest.mark.parametrize("name", sorted(AUTOMATA))
@pytest.mark.parametrize("for_player", [True, False])
@PROPERTY_SETTINGS
@given(battle=battle_decks(), seed=seeds, steps=step_counts, perturb_seed=seeds)
def test_automaton_plays_the_same_turn_without_hidden_information(
    name: str, for_player: bool, battle: Decks, seed: int, steps: int, perturb_seed: int
) -> None:
    """Every registered automaton plays the same whole turn when only hidden info differs."""
    state = _ongoing_state_on_turn(battle, seed, steps, for_player)
    perturbed = perturb_hidden(state, random.Random(perturb_seed), for_player)
    original_bot = RecordingAutomaton(AUTOMATA[name](seed))
    perturbed_bot = RecordingAutomaton(AUTOMATA[name](seed))

    automaton_turn(state, original_bot, for_player=for_player)
    automaton_turn(perturbed, perturbed_bot, for_player=for_player)

    assert original_bot.actions
    assert perturbed_bot.actions == original_bot.actions


@PROPERTY_SETTINGS
@given(battle=battle_decks(), seed=seeds, steps=step_counts)
def test_observation_and_legal_hold_no_engine_objects(
    battle: Decks,
    seed: int,
    steps: int,
) -> None:
    """Observation and legal actions hold no engine objects or mutable containers and hash."""
    state = reachable_state(seed, battle, steps)
    legal = legal_actions(state)
    for for_player in (True, False):
        obs = observe(state, for_player)
        assert _forbidden_parts(obs) == []
        hash(obs)
    for action in legal:
        assert _forbidden_parts(action) == []
        hash(action)


@PROPERTY_SETTINGS
@given(battle=battle_decks(), seed=seeds, steps=step_counts, for_player=st.booleans())
def test_legal_actions_follow_from_the_observation(
    battle: Decks,
    seed: int,
    steps: int,
    for_player: bool,
) -> None:
    """The legal actions can be derived from the observation of the side on turn alone."""
    state = _ongoing_state_on_turn(battle, seed, steps, for_player)
    obs = observe(state, for_player)
    hand = [(card.uid, card.colors, card.cost) for card in obs.hand]
    previous_tabs = None
    if obs.row:
        previous_tabs = obs.row[-1].tabs

    legal = legal_actions(state)

    assert len(legal) == len(set(legal))
    assert set(legal) == expected_legal(hand, previous_tabs, obs.me.energy)


def _card(uid: int, definition: CardDef, tabs: tuple[Tab, ...] = ()) -> GameCard:
    """Return a battle card with the given uid, definition and tabs."""
    return GameCard(uid, CardInstance(definition, tabs))


def rejection_state(for_player: bool) -> BattleState:
    """Return a battle where the side on turn has 1 energy and a red/green tab card in the row."""
    filler = [CardInstance(RED_CARD, ()) for _ in range(5)]
    state = create_battle(1, filler, filler)
    state.player_turn = for_player
    side = state.active_side
    side.energy = 1
    side.hand = [
        _card(HEAVY_UID, HEAVY_CARD),
        _card(BLUE_UID, BLUE_CARD),
        _card(DUAL_UID, DUAL_CARD),
    ]
    side.deck = [_card(DECK_UID, RED_CARD)]
    side.discard = [_card(DISCARD_UID, RED_CARD)]
    state.inactive_side.hand = [_card(OPPONENT_UID, RED_CARD)]
    row_tabs = (Tab(Color.RED, 1), Tab(Color.GREEN, 2))
    state.row = [RowCard(_card(ROW_UID, RED_CARD, row_tabs), paid=1, hand_index=0)]
    return state


@pytest.mark.parametrize(
    "action",
    [
        pytest.param(PlayCard(OPPONENT_UID, connect=False), id="opponent_card"),
        pytest.param(PlayCard(DECK_UID, connect=False), id="own_deck_card"),
        pytest.param(PlayCard(DISCARD_UID, connect=False), id="own_discard_card"),
        pytest.param(PlayCard(HEAVY_UID, connect=False), id="unaffordable_card"),
        pytest.param(PlayCard(BLUE_UID, connect=True), id="connect_without_matching_tab"),
        pytest.param(PlayCard(DUAL_UID, connect=True), id="two_matching_tabs_no_color"),
        pytest.param(
            PlayCard(DUAL_UID, connect=True, tab_color=Color.BLUE),
            id="tab_color_not_matching",
        ),
        pytest.param(
            PlayCard(HEAVY_UID, connect=True, tab_color=Color.RED),
            id="tab_color_one_match",
        ),
    ],
)
@pytest.mark.parametrize("for_player", [True, False])
def test_action_outside_legal_is_rejected(action: PlayCard, for_player: bool) -> None:
    """An automaton returning an action outside legal gets ValueError and the state stays."""
    state = rejection_state(for_player)
    assert action not in legal_actions(state)
    before = snapshot(state)

    with pytest.raises(ValueError):
        automaton_turn(state, FixedAutomaton(action), for_player=for_player)

    assert snapshot(state) == before


def _absolute_module(node: ast.ImportFrom) -> str:
    """Return the absolute module name of a `from ... import` inside the automata package."""
    if node.level == 0:
        return node.module or ""
    package_parts = AUTOMATA_PACKAGE.split(".")
    base_parts = package_parts[: len(package_parts) - (node.level - 1)]
    if node.module:
        base_parts.append(node.module)
    return ".".join(base_parts)


def _imported_names(source: str) -> list[str]:
    """Return the full dotted name of every module and name imported in `source`."""
    names = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            module = _absolute_module(node)
            for alias in node.names:
                names.append(f"{module}.{alias.name}")
    return names


def _is_forbidden(name: str) -> bool:
    """Return True when `name` is a forbidden module or lies inside one."""
    for forbidden in FORBIDDEN_IMPORTS:
        if name == forbidden or name.startswith(forbidden + "."):
            return True
    return False


def test_automata_do_not_import_observe_server_or_text_mode() -> None:
    """No automaton module imports observe, the gRPC server, generated gRPC code or text mode."""
    automata_dir = Path(automata_package.__file__).parent
    for path in automata_dir.glob("*.py"):
        imported = _imported_names(path.read_text(encoding="utf-8"))
        forbidden = [name for name in imported if _is_forbidden(name)]
        assert forbidden == [], path.name
