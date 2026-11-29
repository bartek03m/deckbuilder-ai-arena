"""Tests for the shared automaton turn loop and its use by the gRPC servicer."""

from pathlib import Path

import pytest
from salon_proto import game_pb2 as pb

from salon.automata import turn as turn_module
from salon.automata.cog import Cog
from salon.automata.interface import Action, Automaton, EndTurn, Observation
from salon.automata.turn import MAX_AUTOMATON_STEPS, automaton_turn
from salon.engine.apply import apply
from salon.engine.events import Event
from salon.engine.observation import observe
from salon.engine.rules import legal_actions
from salon.engine.state import BattleResult, BattleState
from salon.grpc_server import convert
from salon.grpc_server import servicer as servicer_module
from salon.grpc_server.servicer import Game
from salon.text_mode import new_battle


class NeverEndingAutomaton:
    """Automaton that always plays the first legal action, which may or may not end the turn."""

    name = "Never"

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


def test_automaton_turn_passes_exact_observation_and_legal_actions() -> None:
    """The first automaton call matches observe(state, False) and legal_actions(state)."""
    state = new_battle(2)
    state, _ = apply(state, EndTurn())
    recorder = RecordingAutomaton(2)
    automaton_turn(state, recorder)
    first_obs, first_legal = recorder.seen[0]
    assert first_obs == observe(state, for_player=False)
    assert first_legal == legal_actions(state)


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


def test_automaton_that_never_ends_turn_raises_runtime_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bot whose turn does not end within the step limit raises RuntimeError."""
    monkeypatch.setattr(turn_module, "MAX_AUTOMATON_STEPS", 1)
    state = new_battle(4)
    state, _ = apply(state, EndTurn())
    with pytest.raises(RuntimeError):
        automaton_turn(state, NeverEndingAutomaton())


def test_automaton_step_limit_is_one_hundred() -> None:
    """The safety limit for one automaton turn is 100 actions."""
    assert MAX_AUTOMATON_STEPS == 100


def started_game(seed: int) -> Game:
    """Return a Game with a started battle for the given seed."""
    game = Game()
    game.StartRun(pb.StartRunRequest(seed=seed), None)
    return game


def test_servicer_end_turn_uses_shared_automaton_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """EndTurn lets the shared automaton_turn play the enemy side with the game's bot."""
    calls: list[tuple[object, object]] = []
    real_turn = turn_module.automaton_turn

    def spy(state: BattleState, bot: Automaton) -> tuple[BattleState, list[Event]]:
        """Record the arguments and delegate to the shared function."""
        calls.append((state, bot))
        return real_turn(state, bot)

    monkeypatch.setattr(servicer_module, "automaton_turn", spy)
    game = started_game(3)
    bot = game.bot
    request = pb.EndTurnRequest(session_id=game.session_id)
    result = game.EndTurn(request, None)
    assert len(calls) == 1
    assert calls[0][1] is bot
    assert result.events


def test_servicer_never_ending_bot_raises_runtime_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bot that does not end its turn within the step limit makes EndTurn raise."""
    monkeypatch.setattr(turn_module, "MAX_AUTOMATON_STEPS", 1)
    game = started_game(3)
    game.bot = NeverEndingAutomaton()
    request = pb.EndTurnRequest(session_id=game.session_id)
    with pytest.raises(RuntimeError, match="automaton turn did not end"):
        game.EndTurn(request, None)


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
    automata_dir = Path(turn_module.__file__).parent
    for path in automata_dir.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "import grpc" not in source, path.name
        assert "from grpc" not in source, path.name
        assert "salon_proto" not in source, path.name


@pytest.mark.parametrize("for_player", [False, True])
def test_automaton_turn_gives_bot_only_observation_and_legal(for_player: bool) -> None:
    """Each bot call gets observe(state, for_player) and legal_actions(state), no state."""
    state = new_battle(6)
    if not for_player:
        state, _ = apply(state, EndTurn())
    recorder = RecordingAutomaton(6)
    automaton_turn(state, recorder, for_player=for_player)
    first_obs, first_legal = recorder.seen[0]
    assert first_obs == observe(state, for_player=for_player)
    assert first_legal == legal_actions(state)
    for obs, legal in recorder.seen:
        assert isinstance(obs, Observation)
        assert not isinstance(obs, BattleState)
        assert not isinstance(legal, BattleState)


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
