"""Helpers that compute move effects from an Observation only, shared by automata."""

from salon.automata.interface import CardView, Observation, PlayCard
from salon.cards import Color, Tab
from salon.engine.battle import MAX_HAND, TURN_DRAW


def play_tab(obs: Observation, action: PlayCard) -> Tab | None:
    """Return the tab this play activates, or None for a new chain."""
    if not action.connect or not obs.row:
        return None

    card = _hand_card(obs, action.card_uid)
    tabs = [tab for tab in obs.row[-1].tabs if tab.color in card.colors]

    if action.tab_color is None:
        return tabs[0]
    for tab in tabs:
        if tab.color == action.tab_color:
            return tab
    raise ValueError(f"no tab of color {action.tab_color}")


def play_cost(obs: Observation, action: PlayCard) -> int:
    """Return the energy this play costs."""
    card = _hand_card(obs, action.card_uid)
    cost = card.cost

    if play_tab(obs, action) is not None:
        return max(0, cost - 1)
    return cost


def play_effects(obs: Observation, action: PlayCard) -> tuple[int, int, int]:
    """Return (damage, shield, draw) this play adds to the row."""
    card = _hand_card(obs, action.card_uid)
    bonus_damage, bonus_shield, bonus_draw = _tab_bonus(play_tab(obs, action))
    return card.damage + bonus_damage, card.shield + bonus_shield, card.draw + bonus_draw


def row_effects(obs: Observation) -> tuple[int, int, int]:
    """Return (damage, shield, draw) the cards in the row add."""
    damage = 0
    shield = 0
    draw = 0

    for card, tab in zip(obs.row, obs.row_tabs, strict=True):
        bonus_damage, bonus_shield, bonus_draw = _tab_bonus(tab)
        damage += card.damage + bonus_damage
        shield += card.shield + bonus_shield
        draw += card.draw + bonus_draw

    return damage, shield, draw


def useful_draw(hand_size: int, draw: int) -> int:
    """Return how many of `draw` extra cards fit in the hand after the base turn draw.

    `hand_size` is the hand at the end of the turn, without the played cards.
    """
    room = MAX_HAND - hand_size - TURN_DRAW  # the base draw fills the hand first
    return max(0, min(draw, room))


def _tab_bonus(tab: Tab | None) -> tuple[int, int, int]:
    """Return (damage, shield, draw) a tab adds, or zeros for no tab."""
    if tab is None:
        return 0, 0, 0
    if tab.color == Color.RED:
        return tab.value, 0, 0
    if tab.color == Color.GREEN:
        return 0, tab.value, 0
    if tab.color == Color.BLUE:
        return 0, 0, tab.value
    return 0, 0, 0


def _hand_card(obs: Observation, uid: int) -> CardView:
    """Return the card with this uid from the hand."""
    for card in obs.hand:
        if card.uid == uid:
            return card
    raise ValueError(f"card {uid} is not in hand")
