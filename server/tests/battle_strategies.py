"""Hypothesis strategies and helpers shared by the engine property and fairness tests."""

from __future__ import annotations

import random
from collections.abc import Iterable, Iterator

from hypothesis import strategies as st

from salon.automata.interface import Action, EndTurn, PlayCard
from salon.cards import CardDef, CardInstance, Color, Tab, load_deck
from salon.engine.apply import apply
from salon.engine.battle import create_battle
from salon.engine.events import Event
from salon.engine.rules import legal_actions
from salon.engine.state import BattleState, GameCard, SideState

BASIC_COLORS = (Color.RED, Color.GREEN, Color.BLUE)
MAX_CARD_COST = 2
MAX_TABS = 2
MAX_TAB_VALUE = 3
MAX_EFFECT = 6
MAX_DRAW_EFFECT = 2
MIN_DECK_SIZE = 6
MAX_DECK_SIZE = 12
STARTER_DECK_ID = "starter"

Decks = tuple[list[CardInstance], list[CardInstance]]
CardFacts = tuple[int, tuple[Color, ...], int]
Step = tuple[BattleState, Action, BattleState, list[Event]]


@st.composite
def card_instances(draw: st.DrawFn) -> CardInstance:
    """Draw a non-Joker card with 1-2 colors and up to 2 tabs (at most 1 when it costs 0)."""
    colors = draw(st.lists(st.sampled_from(BASIC_COLORS), min_size=1, max_size=2, unique=True))
    cost = draw(st.integers(min_value=0, max_value=MAX_CARD_COST))
    max_tabs = MAX_TABS
    if cost == 0:
        max_tabs = 1  # zasady.md 2.3: a card that costs 0 has at most one tab
    tab_colors = draw(st.lists(st.sampled_from(BASIC_COLORS), max_size=max_tabs, unique=True))
    tabs = []
    for tab_color in tab_colors:
        tab_value = draw(st.integers(min_value=0, max_value=MAX_TAB_VALUE))
        tabs.append(Tab(tab_color, tab_value))
    definition = CardDef(
        id="generated",
        name="Generated",
        colors=tuple(colors),
        cost=cost,
        damage=draw(st.integers(min_value=0, max_value=MAX_EFFECT)),
        shield=draw(st.integers(min_value=0, max_value=MAX_EFFECT)),
        draw=draw(st.integers(min_value=0, max_value=MAX_DRAW_EFFECT)),
        rarity="common",
    )
    return CardInstance(definition, tuple(tabs))


def decks() -> st.SearchStrategy[list[CardInstance]]:
    """Return a strategy for one random deck of generated cards."""
    return st.lists(card_instances(), min_size=MIN_DECK_SIZE, max_size=MAX_DECK_SIZE)


@st.composite
def combo_decks(draw: st.DrawFn) -> list[CardInstance]:
    """Draw a deck of two-colored cards with a tab of each color, so connects need tab_color."""
    color_pair = st.lists(st.sampled_from(BASIC_COLORS), min_size=2, max_size=2, unique=True)
    colors = tuple(draw(color_pair))
    size = draw(st.integers(min_value=MIN_DECK_SIZE, max_value=MAX_DECK_SIZE))
    deck = []
    for _ in range(size):
        tabs = []
        for tab_color in colors:
            tab_value = draw(st.integers(min_value=0, max_value=MAX_TAB_VALUE))
            tabs.append(Tab(tab_color, tab_value))
        definition = CardDef(
            id="generated_combo",
            name="Generated Combo",
            colors=colors,
            cost=draw(st.integers(min_value=1, max_value=MAX_CARD_COST)),
            damage=draw(st.integers(min_value=0, max_value=MAX_EFFECT)),
            shield=draw(st.integers(min_value=0, max_value=MAX_EFFECT)),
            draw=draw(st.integers(min_value=0, max_value=MAX_DRAW_EFFECT)),
            rarity="common",
        )
        deck.append(CardInstance(definition, tuple(tabs)))
    return deck


def _starter_decks() -> Decks:
    """Load the starter deck for both sides."""
    return load_deck(STARTER_DECK_ID), load_deck(STARTER_DECK_ID)


def battle_decks() -> st.SearchStrategy[Decks]:
    """Return a strategy for (player deck, enemy deck): starter, random or two-tab combo decks."""
    return st.one_of(
        st.builds(_starter_decks),
        st.tuples(decks(), decks()),
        st.tuples(combo_decks(), combo_decks()),
    )


def play_randomly(
    state: BattleState,
    seed: int,
    steps: int,
    prefer_plays: bool = False,
) -> Iterator[Step]:
    """Play up to `steps` random legal actions and yield each with the states around it.

    Args:
        prefer_plays: End the turn only when no card can be played, so hands run low.

    Yields:
        (state before, action, state after, events) for every action until the battle ends.
    """
    rng = random.Random(seed)
    for _ in range(steps):
        legal = legal_actions(state)
        if not legal:
            return
        choices = legal
        if prefer_plays and len(legal) > 1:
            choices = [action for action in legal if action != EndTurn()]
        action = rng.choice(choices)
        new_state, events = apply(state, action)
        yield state, action, new_state, events
        state = new_state


def reachable_state(seed: int, battle: Decks, steps: int) -> BattleState:
    """Return the state after up to `steps` random legal actions in a new battle."""
    state = create_battle(seed, battle[0], battle[1])
    for _, _, after, _ in play_randomly(state, seed, steps):
        state = after
    return state


def uids(cards: Iterable[GameCard]) -> tuple[int, ...]:
    """Return the uids of `cards` in their order."""
    return tuple(card.uid for card in cards)


def _side_snapshot(side: SideState) -> tuple:
    """Return every value of one side, with its zones as uid tuples."""
    return (
        side.hp,
        side.max_hp,
        side.shield,
        side.energy,
        uids(side.deck),
        uids(side.hand),
        uids(side.discard),
    )


def snapshot(state: BattleState) -> tuple:
    """Return a comparable copy of the whole battle state, the rng state included."""
    row = tuple((entry.card.uid, entry.connected, entry.tab) for entry in state.row)
    return (
        _side_snapshot(state.player),
        _side_snapshot(state.enemy),
        row,
        state.round,
        state.player_turn,
        state.result,
        state.rng.getstate(),
    )


def expected_legal(
    hand: Iterable[CardFacts],
    previous_tabs: tuple[Tab, ...] | None,
    energy: int,
) -> set[Action]:
    """Return the actions the play rules allow for an ongoing battle.

    Args:
        hand: (uid, colors, cost) of every card in the hand of the side on turn.
        previous_tabs: Tabs of the last card in the row, None when the row is empty.
        energy: Energy of the side on turn.
    """
    actions: set[Action] = {EndTurn()}
    for uid, colors, cost in hand:
        if cost <= energy:
            actions.add(PlayCard(card_uid=uid, connect=False))
        if previous_tabs is None or max(0, cost - 1) > energy:
            continue
        matching = [tab.color for tab in previous_tabs if tab.color in colors]
        if len(matching) == 1:
            actions.add(PlayCard(card_uid=uid, connect=True))
        if len(matching) >= 2:
            for tab_color in matching:
                actions.add(PlayCard(card_uid=uid, connect=True, tab_color=tab_color))
    return actions
