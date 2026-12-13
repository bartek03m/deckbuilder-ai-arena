"""Tests for the shared automaton turn loop and its use by the gRPC servicer."""

from pathlib import Path

import pytest
from salon_proto import game_pb2 as pb

from salon import automata as automata_package
from salon.automata.cog import Cog
from salon.automata.interface import Action, EndTurn, Observation, PlayCard
from salon.engine import turn as turn_module
from salon.engine.apply import apply
from salon.engine.events import BattleEnded, Damage, EnergyChanged, Event
from salon.engine.observation import observe
from salon.engine.rules import legal_actions
from salon.engine.state import BattleResult, BattleState, DamageSource
from salon.engine.turn import automaton_turn
from salon.grpc_server import convert
from salon.grpc_server.servicer import Game
from salon.text_mode import new_battle


class FirstLegalAutomaton:
    """Automaton that always plays the first legal action; cards come before EndTurn."""

    name = "FirstLegal"

    def choose_action(self, obs: Observation, legal: list[Action]) -> Action:
        """Return the first legal action; EndTurn is last, so it comes only when no card fits."""
        return legal[0]


class RecordingAutomaton:
    """Automaton recording its arguments next to a real Cog."""

    name = "Recorder"

    def __init__(self, seed: int) -> None:
        """Create an automaton wrapping a real Cog."""
        self.inner = Cog(seed)
        self.seen: list[tuple[Observation, list[Action]]] = []

    def choose_action(self, obs: Observation, legal: list[Action]) -> Action:
        """Record the call and delegate to Cog."""
        self.seen.append((obs, list(legal)))
        return self.inner.choose_action(obs, legal)


def test_automaton_turn_stops_when_turn_passes() -> None:
    """automaton_turn returns with the player on turn or the battle over."""
    state = new_battle(4)
    state, _ = apply(state, EndTurn())
    state, events = automaton_turn(state, Cog(4))
    assert state.player_turn or state.result != BattleResult.ONGOING
    assert events


def test_automaton_turn_does_nothing_on_other_side_turn() -> None:
    """automaton_turn returns at once when it is not the bot's turn."""
    state = new_battle(4)
    new_state, events = automaton_turn(state, Cog(4))
    assert new_state is state
    assert events == []


def test_automaton_turn_for_player_returns_at_once_on_enemy_turn() -> None:
    """With for_player=True nothing happens while the enemy is on turn."""
    state = new_battle(4)
    state, _ = apply(state, EndTurn())
    new_state, events = automaton_turn(state, Cog(4), for_player=True)
    assert new_state is state
    assert events == []


def test_automaton_turn_ends_when_sudden_death_kills_the_next_side() -> None:
    """The player can lose at the start of their turn, right after the automaton's turn."""
    state = new_battle(4)
    state.round = 10
    state, _ = apply(state, EndTurn())      # the automaton's turn in round 10
    state.enemy.hand = []                   # the automaton can only end the turn
    state.player.hp = 4                     # exactly the round 11 loss
    state, events = automaton_turn(state, Cog(4))
    assert events[-1] == BattleEnded(BattleResult.LOST)
    assert state.result == BattleResult.LOST
    assert any(isinstance(e, Damage) and e.source == DamageSource.SUDDEN_DEATH for e in events)
    assert not any(isinstance(e, EnergyChanged) and e.player for e in events)


def test_automaton_turn_over_the_step_limit_raises_runtime_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bot that plays a card instead of ending its turn at the step limit raises."""
    monkeypatch.setattr(turn_module, "MAX_AUTOMATON_STEPS", 1)
    state = new_battle(4)
    state, _ = apply(state, EndTurn())
    assert isinstance(legal_actions(state)[0], PlayCard)
    with pytest.raises(RuntimeError, match="automaton turn did not end"):
        automaton_turn(state, FirstLegalAutomaton())


def started_game(seed: int) -> Game:
    """Return a Game with a started battle for the given seed."""
    game = Game()
    game.StartRun(pb.StartRunRequest(seed=seed), None)
    return game


def test_servicer_end_turn_matches_shared_function_events() -> None:
    """EndTurn returns the player's EndTurn events followed by the shared loop's events."""
    game = started_game(5)
    state_after_end, player_events = apply(game.state, EndTurn())
    _, automaton_events = automaton_turn(state_after_end, Cog(5))
    expected = convert.events_to_proto(player_events + automaton_events)
    request = pb.EndTurnRequest(session_id=game.session_id)
    result = game.EndTurn(request, None)
    assert list(result.events) == list(expected)
    assert game.state.player_turn or game.state.result != BattleResult.ONGOING


def test_automata_modules_do_not_import_grpc() -> None:
    """No module under salon/automata imports gRPC or the generated proto code."""
    automata_dir = Path(automata_package.__file__).parent
    for path in automata_dir.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "import grpc" not in source, path.name
        assert "from grpc" not in source, path.name
        assert "salon_proto" not in source, path.name


@pytest.mark.parametrize("for_player", [False, True])
def test_automaton_turn_gives_bot_its_observation_and_legal_actions(for_player: bool) -> None:
    """The bot gets observe(state, for_player) and legal_actions(state), not the state."""
    state = new_battle(6)
    if not for_player:
        state, _ = apply(state, EndTurn())
    recorder = RecordingAutomaton(6)
    automaton_turn(state, recorder, for_player=for_player)
    first_obs, first_legal = recorder.seen[0]
    assert first_obs == observe(state, for_player=for_player)
    assert first_legal == legal_actions(state)


def test_servicer_end_turn_gives_bot_only_enemy_observations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The servicer's bot only ever sees the enemy-side observation."""
    seen_sides: list[bool] = []
    real_observe = turn_module.observe

    def spy_observe(state: BattleState, for_player: bool) -> Observation:
        """Record the requested side and delegate to the real observe."""
        seen_sides.append(for_player)
        return real_observe(state, for_player=for_player)

    monkeypatch.setattr(turn_module, "observe", spy_observe)
    game = started_game(3)
    game.EndTurn(pb.EndTurnRequest(session_id=game.session_id), None)
    assert seen_sides
    assert set(seen_sides) == {False}


@pytest.mark.parametrize("for_player", [False, True])
def test_on_action_gets_every_action(for_player: bool) -> None:
    """on_action gets the side, the bot's observation, its action and the events, in order."""
    state = new_battle(6)
    if not for_player:
        state, _ = apply(state, EndTurn())
    recorder = RecordingAutomaton(6)
    calls: list[tuple[bool, Observation, Action, list[Event]]] = []

    def on_action(side: bool, obs: Observation, action: Action, events: list[Event]) -> None:
        """Remember the arguments of one call."""
        calls.append((side, obs, action, events))

    _, all_events = automaton_turn(state, recorder, for_player=for_player, on_action=on_action)
    replayed = state
    logged_events = []
    for side, _, action, events in calls:
        assert side == for_player
        replayed, expected_events = apply(replayed, action)
        assert events == expected_events
        logged_events += events
    assert [call[1] for call in calls] == [obs for obs, _ in recorder.seen]
    assert calls[-1][2] == EndTurn()
    assert logged_events == all_events
