"""Battle logs: one JSONL file per battle, and replaying a battle from its file.

Every line is one JSON object with a `type`:

- `battle_start`: format version, seed, hash of the card values, name, HP and deck of both sides.
- `action`: round, side, action, what that side saw before it, and the events of the action.
- `undo`: round and events of the player taking back the last card from the row.
- `battle_end`: result for the player side and number of rounds. "ongoing" is a battle stopped
  at a round limit. A file without this line is a battle that was left unfinished.

Cards are logged as uids. A uid is the place of the card in both decks from `battle_start`,
the player's deck first, then the enemy's. The decks keep the order from before the shuffle.

Events show what the player sees, so cards drawn by the enemy are only colors. `obs` shows
what the deciding side saw, so on the enemy's lines it holds the enemy's whole hand. A model of
the player must learn only from the `obs` of lines where `side` is "player".
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any

from salon.automata.interface import (
    Action,
    CardView,
    EndTurn,
    Observation,
    PlayCard,
    SideView,
)
from salon.cards import CardDef, CardInstance, Color, Tab, load_cards, parse_deck
from salon.engine import events as ev
from salon.engine.apply import apply, undo_last_card
from salon.engine.battle import create_battle
from salon.engine.state import BattleResult, BattleState, GameCard


LOG_VERSION = 1
HASH_LENGTH = 16
PLAYER = "player"
ENEMY = "enemy"
HUMAN_NAME = "Player"  # side name of a person playing


class ReplayError(ValueError):
    """The log cannot be replayed faithfully by this version of the game."""


@dataclass(frozen=True)
class LoggedSide:
    """One side at the start of a battle; `deck` is the list given to `create_battle`."""

    name: str
    hp: int
    deck: list[CardInstance]


def _color_names(colors: tuple[Color, ...]) -> list[str]:
    """Return the colors of a card as a list of names."""
    return [color.value for color in colors]


def _tab_to_dict(tab: Tab) -> dict[str, Any]:
    """Return a tab in the same form as in the deck files."""
    return {"color": tab.color.value, "value": tab.value}


def _side_to_dict(side: LoggedSide) -> dict[str, Any]:
    """Return a side with its deck, one entry per card, so a uid is a place in the decks."""
    deck = []
    for instance in side.deck:
        tabs = [_tab_to_dict(tab) for tab in instance.tabs]
        deck.append({"card": instance.card.id, "tabs": tabs})
    return {"name": side.name, "hp": side.hp, "deck": deck}


def _cards_hash(deck: list[CardInstance]) -> str:
    """Return a short hash of the card values that decide how a battle with `deck` goes.

    It is made from the loaded cards and not from the bytes of cards.json, so new cards,
    other line endings or a renamed card do not make old logs useless.
    """
    values = {}
    for instance in deck:
        card = instance.card
        colors = _color_names(card.colors)
        values[card.id] = [colors, card.cost, card.damage, card.shield, card.draw]
    text = json.dumps(values, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:HASH_LENGTH]


def _action_to_dict(action: Action) -> dict[str, Any]:
    """Return an action in its log form."""
    if isinstance(action, EndTurn):
        return {"type": "end_turn"}
    tab_color = None
    if action.tab_color is not None:
        tab_color = action.tab_color.value
    return {
        "type": "play_card",
        "card": action.card_uid,
        "connect": action.connect,
        "tab_color": tab_color,
    }


def _action_from_dict(data: dict[str, Any]) -> Action:
    """Return the action saved by `_action_to_dict`."""
    if data["type"] == "end_turn":
        return EndTurn()
    tab_color = None
    if data["tab_color"] is not None:
        tab_color = Color(data["tab_color"])
    return PlayCard(card_uid=data["card"], connect=data["connect"], tab_color=tab_color)


def _side_view_to_dict(side: SideView) -> dict[str, int]:
    """Return the numbers of one side that change during a battle."""
    return {
        "hp": side.hp,
        "shield": side.shield,
        "energy": side.energy,
        "deck_count": side.deck_count,
    }


def _uids(cards: tuple[CardView, ...] | tuple[GameCard, ...]) -> list[int]:
    """Return the uids of `cards` in their order."""
    return [card.uid for card in cards]


def _observation_to_dict(obs: Observation) -> dict[str, Any]:
    """Return an observation without what `battle_start` already says: max HP and deck lists."""
    row_tabs = []
    for tab in obs.row_tabs:
        if tab is None:
            row_tabs.append(None)
        else:
            row_tabs.append(_tab_to_dict(tab))
    return {
        "me": _side_view_to_dict(obs.me),
        "opponent": _side_view_to_dict(obs.opponent),
        "hand": _uids(obs.hand),
        "row": _uids(obs.row),
        "row_tabs": row_tabs,
        "discard": _uids(obs.discard),
        "opponent_hand": [_color_names(colors) for colors in obs.opponent_hand],
        "opponent_discard": _uids(obs.opponent_discard),
    }


def _cards_drawn_to_dict(event: ev.CardsDrawn) -> dict[str, Any]:
    """Return drawn cards as the player sees them: own cards as uids, enemy cards as colors."""
    data: dict[str, Any] = {"type": "cards_drawn", "player": event.player, "count": event.count}
    if event.player:
        data["cards"] = _uids(event.cards)
    else:
        data["backs"] = [_color_names(card.instance.card.colors) for card in event.cards]
    return data


def event_to_dict(event: ev.Event) -> dict[str, Any]:
    """Return an event as the player sees it, named as in game.proto.

    Raises:
        TypeError: If the event type has no log form yet.
    """
    if isinstance(event, ev.CardPlayed):
        return {"type": "card_played", "by_player": event.by_player, "card": event.card.uid}
    if isinstance(event, ev.TabActivated):
        return {"type": "tab_activated", "card": event.card_uid, "tab": _tab_to_dict(event.tab)}
    if isinstance(event, ev.Damage):
        return {
            "type": "damage",
            "to_player": event.to_player,
            "amount": event.amount,
            "absorbed": event.absorbed,
            "hp": event.hp,
            "shield": event.shield,
            "source": event.source.value,
        }
    if isinstance(event, ev.ShieldChanged):
        return {"type": "shield_changed", "player": event.player, "value": event.value}
    if isinstance(event, ev.CardsDrawn):
        return _cards_drawn_to_dict(event)
    if isinstance(event, ev.EnergyChanged):
        return {"type": "energy_changed", "player": event.player, "value": event.value}
    if isinstance(event, ev.CardsDiscarded):
        cards = list(event.card_uids)
        return {"type": "cards_discarded", "player": event.player, "cards": cards}
    if isinstance(event, ev.TurnStarted):
        return {"type": "turn_started", "player": event.player, "round": event.round}
    if isinstance(event, ev.BattleEnded):
        return {"type": "battle_ended", "result": event.result.value}
    if isinstance(event, ev.CardReturned):
        return {
            "type": "card_returned",
            "player": event.player,
            "card": event.card.uid,
            "hand_index": event.hand_index,
            "energy": event.energy,
        }
    raise TypeError(f"unknown event: {event!r}")


class GameLog:
    """Writes one battle to a JSONL file. Use it in a `with` block or call `close`."""

    def __init__(self, path: Path) -> None:
        """Create the file, replacing an old one, and its missing parent folders."""
        path.parent.mkdir(parents=True, exist_ok=True)
        # Line buffering keeps every finished line even when the process is killed.
        self._file = path.open("w", encoding="utf-8", newline="\n", buffering=1)

    def __enter__(self) -> GameLog:
        """Return the open log."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Close the file, also when the battle was interrupted."""
        self.close()

    def close(self) -> None:
        """Close the file; closing it again does nothing."""
        self._file.close()

    def _write(self, line: dict[str, Any]) -> None:
        """Write one object as one line."""
        self._file.write(json.dumps(line, separators=(",", ":")) + "\n")

    def write_start(self, seed: int, player: LoggedSide, enemy: LoggedSide) -> None:
        """Write everything needed to create the same battle again."""
        self._write({
            "type": "battle_start",
            "version": LOG_VERSION,
            "seed": seed,
            "cards_hash": _cards_hash(player.deck + enemy.deck),
            PLAYER: _side_to_dict(player),
            ENEMY: _side_to_dict(enemy),
        })

    def write_action(
        self, for_player: bool, obs: Observation, action: Action, events: list[ev.Event]
    ) -> None:
        """Write one action with what its side saw before it. Fits `automaton_turn(on_action=)`."""
        side = ENEMY
        if for_player:
            side = PLAYER
        self._write({
            "type": "action",
            "round": obs.round,
            "side": side,
            "action": _action_to_dict(action),
            "obs": _observation_to_dict(obs),
            "events": [event_to_dict(event) for event in events],
        })

    def write_undo(self, round_number: int, events: list[ev.Event]) -> None:
        """Write that the player took back the last card from the row."""
        self._write({
            "type": "undo",
            "round": round_number,
            "events": [event_to_dict(event) for event in events],
        })

    def write_end(self, result: BattleResult, rounds: int) -> None:
        """Write the result for the player side and the number of rounds."""
        self._write({"type": "battle_end", "result": result.value, "rounds": rounds})


def _battle_from_start(start: dict[str, Any], cards: dict[str, CardDef]) -> BattleState:
    """Create the battle described by a `battle_start` line.

    Raises:
        ReplayError: If the format version or the card values are not the current ones.
    """
    if start["version"] != LOG_VERSION:
        raise ReplayError(f"log version is {start['version']}, expected {LOG_VERSION}")
    player = start[PLAYER]
    enemy = start[ENEMY]
    player_deck = parse_deck({"id": PLAYER, "cards": player["deck"]}, cards)
    enemy_deck = parse_deck({"id": ENEMY, "cards": enemy["deck"]}, cards)
    if _cards_hash(player_deck + enemy_deck) != start["cards_hash"]:
        raise ReplayError("the cards have changed since this battle was logged")
    return create_battle(
        start["seed"], player_deck, enemy_deck, player_hp=player["hp"], enemy_hp=enemy["hp"]
    )


def replay(path: Path, cards: dict[str, CardDef] | None = None) -> BattleState:
    """Play a logged battle again and return its final state.

    A change of the rules in the engine is not detected, only a change of the cards.

    Args:
        path: The JSONL file of one battle.
        cards: Card definitions by id, the current cards.json by default.

    Raises:
        ReplayError: If the log is empty, has another format version, or the cards have
            changed since.
        CardDataError: If a logged card does not exist any more.
    """
    if cards is None:
        cards = load_cards()
    with path.open(encoding="utf-8") as file:
        first_line = file.readline()
        if not first_line:
            raise ReplayError(f"the log is empty: {path}")
        state = _battle_from_start(json.loads(first_line), cards)
        for text in file:
            line = json.loads(text)
            if line["type"] == "action":
                state, _ = apply(state, _action_from_dict(line["action"]))
            elif line["type"] == "undo":
                state, _ = undo_last_card(state)
    return state
