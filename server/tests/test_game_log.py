"""Tests for battle logs: what is written, how it is replayed and how the server logs."""

from __future__ import annotations

import json
import random
from dataclasses import replace
from pathlib import Path
from typing import Any, get_args

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from salon_proto import game_pb2 as pb

from battle_strategies import (
    BASIC_COLORS,
    MAX_DECK_SIZE,
    MAX_TAB_VALUE,
    MAX_TABS,
    MIN_DECK_SIZE,
    Decks,
    snapshot,
)
from salon.automata.interface import CardView, EndTurn, Observation, SideView
from salon.cards import MAX_TABS_FREE_CARD, CardDef, CardInstance, Color, Tab, parse_deck
from salon.engine import events as ev
from salon.engine.apply import apply, undo_last_card
from salon.engine.battle import create_battle
from salon.engine.observation import observe
from salon.engine.rules import can_undo, legal_actions
from salon.engine.state import BattleResult, BattleState, GameCard
from salon.game_log import GameLog, LoggedSide, ReplayError, event_to_dict, replay
from salon.grpc_server import convert
from salon.grpc_server.main import create_game
from salon.grpc_server.servicer import Game

PLAYER_HP = 50
ENEMY_HP = 30
UNDO_CHANCE = 0.3
CARDS = {
    "slash": CardDef("slash", "Slash", (Color.RED,), 1, 5, 0, 0, "common"),
    "wall": CardDef("wall", "Wall", (Color.GREEN,), 2, 0, 8, 0, "common"),
    "idea": CardDef("idea", "Idea", (Color.BLUE,), 0, 0, 0, 1, "common"),
    "ram": CardDef("ram", "Ram", (Color.RED, Color.GREEN), 2, 4, 3, 0, "uncommon"),
    "feint": CardDef("feint", "Feint", (Color.RED, Color.BLUE), 1, 2, 0, 1, "uncommon"),
}
TWO_COLOR_CARD = GameCard(3, CardInstance(CARDS["ram"], ()))
BLUE_CARD = GameCard(4, CardInstance(CARDS["idea"], ()))


@st.composite
def logged_decks(draw: st.DrawFn) -> list[CardInstance]:
    """Draw a deck of the cards above, most with two tabs, so some connects need a tab color."""
    deck = []
    size = draw(st.integers(min_value=MIN_DECK_SIZE, max_value=MAX_DECK_SIZE))
    tab_values = st.integers(min_value=0, max_value=MAX_TAB_VALUE)
    for _ in range(size):
        card = CARDS[draw(st.sampled_from(sorted(CARDS)))]
        tab_count = MAX_TABS
        if card.cost == 0:
            tab_count = MAX_TABS_FREE_CARD
        colors = draw(st.permutations(BASIC_COLORS))[:tab_count]
        tabs = tuple(Tab(color, draw(tab_values)) for color in colors)
        deck.append(CardInstance(card, tabs))
    return deck


def read_lines(path: Path) -> list[dict[str, Any]]:
    """Return every line of a log as an object."""
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def log_random_battle(
    path: Path, seed: int, decks: Decks, steps: int
) -> tuple[BattleState, list[Observation]]:
    """Log up to `steps` random actions and undos; return the last state and what was seen."""
    rng = random.Random(seed)
    state = create_battle(seed, decks[0], decks[1], player_hp=PLAYER_HP, enemy_hp=ENEMY_HP)
    seen = []
    with GameLog(path) as log:
        log.write_start(
            seed,
            LoggedSide("Left", PLAYER_HP, decks[0]),
            LoggedSide("Right", ENEMY_HP, decks[1]),
        )
        for _ in range(steps):
            if state.player_turn and can_undo(state) and rng.random() < UNDO_CHANCE:
                state, events = undo_last_card(state)
                log.write_undo(state.round, events)
                continue
            legal = legal_actions(state)
            if not legal:
                break
            for_player = state.player_turn
            obs = observe(state, for_player=for_player)
            action = rng.choice(legal)
            state, events = apply(state, action)
            log.write_action(for_player, obs, action, events)
            seen.append(obs)
    return state, seen


def fixed_decks() -> Decks:
    """Return two different decks made of every test card."""
    player_deck = []
    for card in CARDS.values():
        player_deck += [CardInstance(card, (Tab(Color.RED, 1),)), CardInstance(card, ())]
    return player_deck, list(reversed(player_deck))


@given(
    seed=st.integers(min_value=0, max_value=10_000),
    decks=st.tuples(logged_decks(), logged_decks()),
    steps=st.integers(min_value=0, max_value=80),
)
@settings(max_examples=60, deadline=None)
def test_replay_gives_the_same_final_state(
    tmp_path_factory: pytest.TempPathFactory, seed: int, decks: Decks, steps: int
) -> None:
    """Seed, decks, actions and undos from a log lead to the same state, the rng included."""
    path = tmp_path_factory.mktemp("log") / "battle.jsonl"
    state, _ = log_random_battle(path, seed, decks, steps)
    assert snapshot(replay(path, CARDS)) == snapshot(state)


def test_server_battle_with_undos_can_be_replayed(tmp_path: Path) -> None:
    """A whole battle played through the server, undos included, replays to the same state."""
    game = Game(log_dir=tmp_path)
    game.StartRun(pb.StartRunRequest(seed=5), None)
    rng = random.Random(5)
    while game.state.result == BattleResult.ONGOING:
        if can_undo(game.state) and rng.random() < UNDO_CHANCE:
            game.UndoCard(pb.UndoCardRequest(session_id=game.session_id), None)
            continue
        action = rng.choice(legal_actions(game.state))
        if action == EndTurn():
            game.EndTurn(pb.EndTurnRequest(session_id=game.session_id), None)
            continue
        tab_color = pb.COLOR_UNSPECIFIED
        if action.tab_color is not None:
            tab_color = convert.color_to_proto(action.tab_color)
        request = pb.PlayCardRequest(
            session_id=game.session_id,
            card_uid=action.card_uid,
            connect=action.connect,
            tab_color=tab_color,
        )
        game.PlayCard(request, None)
    path = next(tmp_path.iterdir())
    lines = read_lines(path)
    assert [lines[0]["player"]["name"], lines[0]["enemy"]["name"]] == ["Player", "Cog"]
    assert "undo" in [line["type"] for line in lines]
    assert lines[-1] == {
        "type": "battle_end",
        "result": game.state.result.value,
        "rounds": game.state.round,
    }
    assert snapshot(replay(path)) == snapshot(game.state)


def test_replay_rejects_changed_cards(tmp_path: Path) -> None:
    """A log of cards with other values is refused, while a new card in the game is fine."""
    path = tmp_path / "battle.jsonl"
    log_random_battle(path, 1, fixed_decks(), 10)
    new_card = replace(CARDS["slash"], id="new")
    replay(path, CARDS | {"new": new_card})
    with pytest.raises(ReplayError, match="cards have changed"):
        replay(path, CARDS | {"slash": replace(CARDS["slash"], damage=6)})


def test_drawn_cards_are_hidden_only_for_the_enemy() -> None:
    """Cards drawn by the enemy are logged only as colors, the player's cards as uids."""
    cards = (TWO_COLOR_CARD, BLUE_CARD)
    enemy_draw = event_to_dict(ev.CardsDrawn(player=False, count=2, cards=cards))
    player_draw = event_to_dict(ev.CardsDrawn(player=True, count=2, cards=cards))
    assert enemy_draw == {
        "type": "cards_drawn",
        "player": False,
        "count": 2,
        "backs": [["red", "green"], ["blue"]],
    }
    assert player_draw == {"type": "cards_drawn", "player": True, "count": 2, "cards": [3, 4]}


def test_every_event_type_has_a_log_form() -> None:
    """Every engine event can be written as JSON, so a new event cannot be forgotten."""
    samples = [
        ev.CardPlayed(by_player=True, card=TWO_COLOR_CARD),
        ev.TabActivated(card_uid=3, tab=Tab(Color.RED, 2)),
        ev.Damage(to_player=True, amount=5, absorbed=2, hp=20, shield=0),
        ev.ShieldChanged(player=True, value=4),
        ev.CardsDrawn(player=True, count=1, cards=(TWO_COLOR_CARD,)),
        ev.EnergyChanged(player=True, value=3),
        ev.CardsDiscarded(player=True, card_uids=(3, 4)),
        ev.TurnStarted(player=True, round=2),
        ev.BattleEnded(BattleResult.WON),
        ev.CardReturned(player=True, card=TWO_COLOR_CARD, hand_index=0, energy=3),
    ]
    assert {type(sample) for sample in samples} == set(get_args(ev.Event))
    names = set()
    for sample in samples:
        names.add(json.loads(json.dumps(event_to_dict(sample)))["type"])
    assert len(names) == len(samples)


def card_views(start: dict[str, Any]) -> list[CardView]:
    """Return the view of every card from a `battle_start` line; its index is its uid."""
    views = []
    for side in ("player", "enemy"):
        for instance in parse_deck({"id": side, "cards": start[side]["deck"]}, CARDS):
            card = instance.card
            views.append(CardView(
                uid=len(views),
                def_id=card.id,
                name=card.name,
                colors=card.colors,
                cost=card.cost,
                damage=card.damage,
                shield=card.shield,
                draw=card.draw,
                tabs=instance.tabs,
            ))
    return views


def decode_observation(line: dict[str, Any], start: dict[str, Any]) -> Observation:
    """Rebuild the full observation of an `action` line with the help of `battle_start`."""
    views = card_views(start)
    player_cards = len(start["player"]["deck"])
    player_deck = tuple(views[:player_cards])
    enemy_deck = tuple(views[player_cards:])
    own, other = (start["player"], player_deck), (start["enemy"], enemy_deck)
    if line["side"] == "enemy":
        own, other = other, own
    obs = line["obs"]

    def cards(uids: list[int]) -> tuple[CardView, ...]:
        """Return the views of the cards with these uids."""
        return tuple(views[uid] for uid in uids)

    def side(numbers: dict[str, int], max_hp: int, discard: list[int]) -> SideView:
        """Return one side with the numbers that the log leaves out."""
        return SideView(max_hp=max_hp, discard_count=len(discard), **numbers)

    row_tabs = []
    for tab in obs["row_tabs"]:
        if tab is None:
            row_tabs.append(None)
        else:
            row_tabs.append(Tab(Color(tab["color"]), tab["value"]))
    opponent_hand = []
    for colors in obs["opponent_hand"]:
        opponent_hand.append(tuple(Color(color) for color in colors))
    return Observation(
        me=side(obs["me"], own[0]["hp"], obs["discard"]),
        opponent=side(obs["opponent"], other[0]["hp"], obs["opponent_discard"]),
        hand=cards(obs["hand"]),
        row=cards(obs["row"]),
        row_tabs=tuple(row_tabs),
        deck_list=own[1],
        discard=cards(obs["discard"]),
        opponent_hand=tuple(opponent_hand),
        opponent_deck_list=other[1],
        opponent_discard=cards(obs["opponent_discard"]),
        round=line["round"],
    )


def test_compact_observation_can_be_decoded(tmp_path: Path) -> None:
    """The uids and the decks from `battle_start` give back all that the side saw."""
    path = tmp_path / "battle.jsonl"
    _, seen = log_random_battle(path, 3, fixed_decks(), 60)
    lines = read_lines(path)
    actions = [line for line in lines if line["type"] == "action"]
    assert {line["side"] for line in actions} == {"player", "enemy"}
    assert [decode_observation(line, lines[0]) for line in actions] == seen


def test_log_dir_variable_turns_on_server_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server logs only with SALON_LOG_DIR, and then every StartRun gets its own file."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SALON_LOG_DIR", "")
    create_game().StartRun(pb.StartRunRequest(seed=1), None)
    assert list(tmp_path.iterdir()) == []

    monkeypatch.setenv("SALON_LOG_DIR", str(tmp_path / "logs"))
    game = create_game()
    game.StartRun(pb.StartRunRequest(seed=1), None)
    game.EndTurn(pb.EndTurnRequest(session_id=game.session_id), None)
    game.StartRun(pb.StartRunRequest(seed=2), None)
    first, second = sorted((tmp_path / "logs").iterdir())
    first_lines = read_lines(first)
    assert first_lines[0]["seed"] == 1
    assert first_lines[1]["action"] == {"type": "end_turn"}
    assert "battle_end" not in [line["type"] for line in first_lines]
    assert [line["seed"] for line in read_lines(second)] == [2]
    game.log.close()
