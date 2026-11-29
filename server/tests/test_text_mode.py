"""Tests for the terminal text mode: play, watch, formatters and the CLI."""

from __future__ import annotations

import copy
import ctypes
import io
import re
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from salon import text_mode
from salon.automata import turn as turn_module
from salon.automata.cog import Cog
from salon.automata.interface import Action, EndTurn, Observation, PlayCard
from salon.automata.turn import automaton_turn
from salon.cards import CardInstance, Color, Tab
from salon.engine.apply import apply
from salon.engine.events import (
    BattleEnded,
    CardPlayed,
    CardsDiscarded,
    CardsDrawn,
    Damage,
    EnergyChanged,
    Event,
    ShieldChanged,
    TabActivated,
)
from salon.engine.observation import observe
from salon.engine.rules import legal_actions
from salon.engine.state import BattleResult, BattleState, GameCard, RowCard
from salon.grpc_server import servicer as servicer_module
from salon.grpc_server.servicer import Game
from salon.text_mode import (
    UnknownAutomatonError,
    create_automaton,
    format_action,
    format_card,
    format_colors,
    format_event,
    format_state,
    format_tab,
    main,
    new_battle,
    play,
    should_use_color,
    watch,
)

NUMBERED_LINE = re.compile(r"^\s+(\d+)\. ")
ANSI_CODE = re.compile(r"\033\[[0-9;]*m")
ESCAPE_CHAR = "\033"


class ScriptedPlayer:
    """Scripted input that picks a numbered action from the lines written so far."""

    def __init__(self, pick: str) -> None:
        """Store the strategy: 'first', 'last' or a fixed text."""
        self.pick = pick
        self.lines: list[str] = []

    def write(self, text: str) -> None:
        """Collect one written block of text."""
        self.lines.append(text)

    def read_line(self, prompt: str) -> str:
        """Return the next scripted answer."""
        if self.pick == "first":
            return "1"
        if self.pick == "last":
            return str(self._last_number())
        return self.pick

    def _last_number(self) -> int:
        """Return the highest action number of the most recent list."""
        highest = 0
        for text in reversed(self.lines):
            match = NUMBERED_LINE.match(text)
            if match is None:
                if highest:
                    break
                continue
            number = int(match.group(1))
            if number > highest:
                highest = number
        return highest


def run_play(seed: int, pick: str, debug: bool = False) -> tuple[BattleResult, list[str]]:
    """Play one scripted battle and return the result with the written lines."""
    player = ScriptedPlayer(pick)
    result = play(seed, "cog", read_line=player.read_line, write=player.write, debug=debug)
    return result, player.lines


def lines_from_inputs(seed: int, answers: list[str]) -> tuple[BattleResult, list[str]]:
    """Play with a fixed list of answers, then EOF."""
    remaining = list(answers)
    lines: list[str] = []

    def read_line(prompt: str) -> str:
        """Return the next answer or raise EOFError."""
        if not remaining:
            raise EOFError
        return remaining.pop(0)

    result = play(seed, "cog", read_line=read_line, write=lines.append)
    return result, lines


@pytest.mark.parametrize("pick", ["first", "last"])
@given(seed=st.integers(0, 10_000))
@settings(max_examples=8, deadline=None)
def test_scripted_battle_finishes_and_is_deterministic(seed: int, pick: str) -> None:
    """Always picking the first or last action ends in WON or LOST, the same way for a seed."""
    result, lines = run_play(seed, pick)
    repeated_result, repeated_lines = run_play(seed, pick)
    assert result in (BattleResult.WON, BattleResult.LOST)
    assert lines[-1] in ("You won the battle!", "You lost the battle.")
    assert repeated_result == result
    assert repeated_lines == lines


def test_play_defaults_match_the_servicer_setup() -> None:
    """text_mode play defaults equal the Game defaults and the servicer decks."""
    game = Game()
    state = new_battle(1)
    assert text_mode.PLAYER_HP == game.player_hp
    assert text_mode.ENEMY_HP == game.enemy_hp
    assert text_mode.DECK_ID == servicer_module.PLAYER_DECK
    assert text_mode.DECK_ID == servicer_module.ENEMY_DECK
    assert state.player.hp == game.player_hp
    assert state.player.max_hp == game.player_hp
    assert state.enemy.hp == game.enemy_hp
    assert state.enemy.max_hp == game.enemy_hp


def test_new_battle_uses_the_given_hp() -> None:
    """new_battle sets current and maximum HP from its arguments."""
    state = new_battle(1, player_hp=7, enemy_hp=9)
    assert (state.player.hp, state.player.max_hp) == (7, 7)
    assert (state.enemy.hp, state.enemy.max_hp) == (9, 9)


def test_play_prints_seed_first() -> None:
    """The seed is the first printed line, so a battle can be replayed."""
    _, lines = lines_from_inputs(42, [])
    assert lines[0] == "Seed: 42"


HUGE_NUMBER = "9" * 5000


@pytest.mark.parametrize("bad_input", ["abc", "0", "999", "-1", "", "1_0", HUGE_NUMBER])
def test_bad_input_asks_again_and_keeps_state(bad_input: str) -> None:
    """Invalid input prints a hint and the same state and list are asked again."""
    result, lines = lines_from_inputs(3, [bad_input, bad_input, "q"])
    hints = [line for line in lines if line.startswith("Enter a number from 1 to")]
    assert len(hints) == 2
    assert result == BattleResult.ONGOING
    state_blocks = [line for line in lines if line.startswith("--- Round")]
    assert len(state_blocks) == 1


@pytest.mark.parametrize("word", ["q", "quit", "exit", " Q "])
def test_quit_words_end_battle_cleanly(word: str) -> None:
    """Quit words end the battle with ONGOING and no exception."""
    result, lines = lines_from_inputs(5, [word])
    assert result == BattleResult.ONGOING
    assert lines[-1] == "You left the battle."


def test_eof_ends_battle_cleanly() -> None:
    """EOF on input ends the battle with ONGOING and no exception."""
    result, lines = lines_from_inputs(5, [])
    assert result == BattleResult.ONGOING
    assert lines[-1] == "You left the battle."


def test_different_seeds_give_different_output() -> None:
    """Different seeds do not print the same battle."""
    _, first_lines = run_play(1, "first")
    _, second_lines = run_play(2, "first")
    assert first_lines != second_lines


def test_unknown_automaton_lists_available_names() -> None:
    """An unknown name raises an error that lists cog."""
    with pytest.raises(UnknownAutomatonError) as error_info:
        create_automaton("nope", 1)
    assert "cog" in str(error_info.value)
    assert isinstance(error_info.value, ValueError)


def test_play_unknown_automaton_raises() -> None:
    """play rejects an unknown automaton name."""
    with pytest.raises(UnknownAutomatonError):
        play(1, "nope", read_line=lambda prompt: "q", write=lambda text: None)


def test_create_automaton_is_case_insensitive() -> None:
    """The registry lookup ignores case and surrounding spaces."""
    bot = create_automaton(" CoG ", 1)
    assert isinstance(bot, Cog)


def test_main_unknown_automaton_exits_with_error(capsys: pytest.CaptureFixture) -> None:
    """The CLI prints the available names and exits with code 2."""
    with pytest.raises(SystemExit) as exit_info:
        main(["--automaton", "nope", "--seed", "1"])
    assert exit_info.value.code == 2
    assert "available: cog" in capsys.readouterr().err


def test_main_watch_with_seed_runs_and_prints(capsys: pytest.CaptureFixture) -> None:
    """The CLI --watch mode finishes without input and prints the seed."""
    exit_code = main(["--watch", "--seed", "3"])
    output = capsys.readouterr().out
    assert exit_code == 0
    assert "Seed: 3" in output


def test_main_without_seed_prints_a_random_seed(capsys: pytest.CaptureFixture) -> None:
    """A missing --seed draws a seed and prints it."""
    main(["--watch"])
    first_line = capsys.readouterr().out.splitlines()[0]
    assert re.fullmatch(r"Seed: \d+", first_line)


def test_main_play_reads_stdin_and_quits(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """The CLI play mode reads standard input and quits on 'q'."""
    monkeypatch.setattr("sys.stdin", io.StringIO("q\n"))
    exit_code = main(["--seed", "4"])
    assert exit_code == 0
    assert "You left the battle." in capsys.readouterr().out


def test_player_view_shows_numbers_and_hand() -> None:
    """The player view shows HP, Shield, Energy, Deck, Discard, round, hand and row."""
    state = new_battle(7)
    text = format_state(state)
    assert "Round 1" in text
    assert "Player: HP 50/50" in text
    assert "Enemy : HP 30/30" in text
    for label in ("Shield", "Energy", "Deck", "Discard", "Player hand:", "Row:"):
        assert label in text
    for card in state.player.hand:
        assert format_card(card) in text
        assert f"cost {card.instance.card.cost}" in text


@given(seed=st.integers(0, 5000))
@settings(max_examples=30, deadline=None)
def test_player_view_hides_enemy_hand_details(seed: int) -> None:
    """Without debug the enemy hand is only color tokens and no deck order."""
    state = new_battle(seed)
    text = format_state(state)
    enemy_line = [line for line in text.splitlines() if line.startswith("Enemy hand:")][0]
    for card in state.enemy.hand:
        assert card.instance.card.name not in enemy_line
    tokens = enemy_line[len("Enemy hand:"):].split()
    assert len(tokens) == len(state.enemy.hand)
    for token in tokens:
        assert re.fullmatch(r"\[[A-Z/]+\]", token)
    assert "[debug]" not in text


def test_debug_view_shows_enemy_hand_and_decks() -> None:
    """With debug the enemy hand names and both deck orders are printed."""
    state = new_battle(7)
    text = format_state(state, debug=True)
    assert "[debug] Enemy hand:" in text
    assert "[debug] Enemy deck, top first:" in text
    assert "[debug] Player deck, top first:" in text
    for card in state.enemy.hand:
        assert format_card(card) in text


def test_play_debug_flag_changes_output_only() -> None:
    """Debug adds text but the battle result stays the same."""
    plain_result, plain_lines = run_play(8, "first", debug=False)
    debug_result, debug_lines = run_play(8, "first", debug=True)
    assert plain_result == debug_result
    assert not any("[debug]" in line for line in plain_lines)
    assert any("[debug]" in line for line in debug_lines)


def connect_actions_in(state: BattleState) -> list[PlayCard]:
    """Return the legal plays that connect to the row."""
    connecting: list[PlayCard] = []
    for action in legal_actions(state):
        if isinstance(action, PlayCard) and action.connect:
            connecting.append(action)
    return connecting


def advance_one_step(state: BattleState, seed: int) -> BattleState:
    """Play the first non-connecting card, or attack and let Cog answer."""
    for action in legal_actions(state):
        if isinstance(action, PlayCard) and not action.connect:
            new_state, _ = apply(state, action)
            return new_state
    new_state, _ = apply(state, EndTurn())
    new_state, _ = automaton_turn(new_state, Cog(seed))
    return new_state


def find_state_with_connect(max_seed: int = 60) -> tuple[BattleState, list[PlayCard]]:
    """Return a state where the player can connect, or fail when none is found."""
    for seed in range(max_seed):
        state = new_battle(seed)
        for _ in range(25):
            if state.result != BattleResult.ONGOING:
                break
            connecting = connect_actions_in(state)
            if connecting:
                return state, connecting
            state = advance_one_step(state, seed)
    pytest.fail("no seed offered a connecting play")


def test_row_shows_connection() -> None:
    """A row card played with a connect action is shown with the tab it connected via."""
    state, connecting = find_state_with_connect()
    next_state, events = apply(state, connecting[0])
    tab_events = [event for event in events if isinstance(event, TabActivated)]
    assert tab_events
    connected_tab = tab_events[0].tab
    assert next_state.row[-1].tab == connected_tab
    text = format_state(next_state)
    assert f"connected via {format_tab(connected_tab)}" in text


def test_unconnected_row_has_no_connection_text() -> None:
    """A row built only of unconnected plays shows no 'connected via' text."""
    state = new_battle(7)
    for action in legal_actions(state):
        if isinstance(action, PlayCard) and not action.connect:
            state, _ = apply(state, action)
            break
    assert state.row
    assert "connected via" not in format_state(state)


def test_connect_label_matches_energy_and_tab_from_engine() -> None:
    """A connect label shows the energy apply spends and the tab of the TabActivated event."""
    state, connecting = find_state_with_connect()
    for action in connecting:
        next_state, events = apply(state, action)
        spent = state.active_side.energy - next_state.active_side.energy
        tab_events = [event for event in events if isinstance(event, TabActivated)]
        label = format_action(action, state)
        assert f"for {spent} energy" in label
        assert f"activates tab {format_tab(tab_events[0].tab)}" in label


def build_two_tab_state(card_cost: int) -> BattleState:
    """Return a state where one hand card matches both tabs of the last row card."""
    state = new_battle(1)
    previous_instance = CardInstance(
        card=replace(state.player.hand[0].instance.card, colors=(Color.BLUE,)),
        tabs=(Tab(Color.RED, 2), Tab(Color.GREEN, 1)),
    )
    two_color_card = replace(
        state.player.hand[1].instance.card, colors=(Color.RED, Color.GREEN), cost=card_cost
    )
    hand_card = GameCard(uid=900, instance=CardInstance(card=two_color_card, tabs=()))
    state.row = [RowCard(card=GameCard(uid=901, instance=previous_instance), connected=False)]
    state.player.hand = [hand_card]
    state.player.energy = 5
    return state


@pytest.mark.parametrize("card_cost", [0, 1, 2, 3])
def test_connect_with_tab_color_names_the_chosen_tab(card_cost: int) -> None:
    """Each tab_color connect is labelled with the tab of that color and the spent energy."""
    state = build_two_tab_state(card_cost)
    connecting = connect_actions_in(state)
    colors = {action.tab_color for action in connecting}
    assert colors == {Color.RED, Color.GREEN}
    for action in connecting:
        next_state, events = apply(state, action)
        spent = state.active_side.energy - next_state.active_side.energy
        tab_event = [event for event in events if isinstance(event, TabActivated)][0]
        label = format_action(action, state)
        assert tab_event.tab.color == action.tab_color
        assert f"activates tab {format_tab(tab_event.tab)}" in label
        assert f"for {spent} energy" in label


def test_connect_never_costs_more_than_starting_a_new_chain() -> None:
    """For the same card the connect label never shows more energy than the plain play."""
    state, connecting = find_state_with_connect()
    for connect_action in connecting:
        plain_action = PlayCard(card_uid=connect_action.card_uid, connect=False)
        connect_next, _ = apply(state, connect_action)
        plain_next, _ = apply(state, plain_action)
        connect_spent = state.active_side.energy - connect_next.active_side.energy
        plain_spent = state.active_side.energy - plain_next.active_side.energy
        assert connect_spent <= plain_spent
        assert f"for {plain_spent} energy" in format_action(plain_action, state)


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        (CardsDrawn(True, 1), "Player drew 1 card"),
        (CardsDrawn(True, 3), "Player drew 3 cards"),
        (CardsDiscarded(False, (7,)), "Enemy discarded 1 card"),
        (CardsDiscarded(False, (7, 8)), "Enemy discarded 2 cards"),
    ],
)
def test_card_counts_use_singular_and_plural(event: Event, expected: str) -> None:
    """Drew and discarded events say '1 card' and 'N cards'."""
    assert format_event(event) == expected


def test_actions_are_numbered_from_legal_actions() -> None:
    """Every legal action is listed once, in order, and EndTurn is Attack!."""
    state = new_battle(9)
    lines: list[str] = []
    play(9, "cog", read_line=lambda prompt: "q", write=lines.append)
    numbered = [line for line in lines if NUMBERED_LINE.match(line)]
    legal = legal_actions(state)
    assert len(numbered) == len(legal)
    assert any("Attack!" in line for line in numbered)
    for number, line in enumerate(numbered, start=1):
        assert NUMBERED_LINE.match(line).group(1) == str(number)


def test_format_action_for_every_legal_action_in_a_battle() -> None:
    """format_action describes every legal action along a played battle."""
    state = new_battle(13)
    for _ in range(40):
        if state.result != BattleResult.ONGOING:
            break
        actions = legal_actions(state)
        for action in actions:
            assert format_action(action, state)
        state, _ = apply(state, actions[0])
        if not state.player_turn:
            state, _ = automaton_turn(state, Cog(13))


def test_end_turn_label_is_attack() -> None:
    """EndTurn is described as Attack!."""
    state = new_battle(1)
    assert format_action(EndTurn(), state).startswith("Attack!")


def sample_events() -> list[Event]:
    """Build one example of every Event type."""
    state = new_battle(1)
    card = state.player.hand[0]
    return [
        CardPlayed(True, card),
        TabActivated(card.uid, Tab(Color.RED, 2)),
        Damage(False, 5, 2),
        ShieldChanged(True, 3),
        CardsDrawn(False, 2),
        EnergyChanged(True, 4),
        CardsDiscarded(True, (1, 2, 3)),
        BattleEnded(BattleResult.WON),
    ]


def test_sample_events_cover_every_event_type() -> None:
    """The sample list has one instance of each member of the Event union."""
    event_types = set(Event.__args__)
    sample_types = {type(event) for event in sample_events()}
    assert sample_types == event_types


@pytest.mark.parametrize("event", sample_events(), ids=lambda event: type(event).__name__)
def test_format_event_returns_text_for_every_event(event: Event) -> None:
    """format_event gives a non-empty single-line text for each Event type."""
    text = format_event(event)
    assert text
    assert "\n" not in text


def test_format_event_rejects_unknown_event() -> None:
    """An object that is not an Event raises TypeError."""
    with pytest.raises(TypeError):
        format_event(object())


def test_enemy_events_are_printed() -> None:
    """The automaton's plays appear in the output as enemy events."""
    _, lines = run_play(3, "last")
    enemy_plays = [line for line in lines if "Enemy played" in line]
    assert enemy_plays
    assert any("plays ---" in line for line in lines)


def test_all_output_is_ascii() -> None:
    """Output stays ASCII so legacy Windows consoles do not break."""
    _, lines = run_play(3, "first", debug=True)
    for line in lines:
        assert line.isascii()


@given(seed=st.integers(0, 3000))
@settings(max_examples=12, deadline=None)
def test_watch_finishes_with_a_result_and_is_deterministic(seed: int) -> None:
    """Watching ends with a result and a summary line, and the same seed prints the same text."""
    lines: list[str] = []
    repeated_lines: list[str] = []
    result = watch(seed, "cog", write=lines.append)
    repeated_result = watch(seed, "cog", write=repeated_lines.append)
    assert result in (BattleResult.WON, BattleResult.LOST, BattleResult.ONGOING)
    assert lines[0] == f"Seed: {seed}"
    assert lines[-1].startswith(("Battle over", "Stopped after"))
    assert repeated_result == result
    assert repeated_lines == lines


def test_watch_unknown_automaton_raises() -> None:
    """watch rejects an unknown automaton name."""
    with pytest.raises(UnknownAutomatonError):
        watch(1, "nope", write=lambda text: None)


def test_text_mode_does_not_import_grpc() -> None:
    """The module source does not import gRPC or salon_proto."""
    source = Path(text_mode.__file__).read_text(encoding="utf-8")
    assert "import grpc" not in source
    assert "salon_proto" not in source


BotCall = tuple[Observation, list[Action], Action]
ExpectedCall = tuple[bool, Observation, list[Action]]


class RecordingBot:
    """Cog wrapper that records every observation, legal list and chosen action."""

    name = "Recording"

    def __init__(self, seed: int, calls: list[BotCall]) -> None:
        """Wrap a real Cog with the same seed and share the list that collects the calls."""
        self.inner = Cog(seed)
        self.calls = calls

    def choose_action(self, obs: Observation, legal: list[Action]) -> Action:
        """Record the call and return the Cog choice."""
        action = self.inner.choose_action(obs, legal)
        self.calls.append((obs, list(legal), action))
        return action


def run_recorded(
    runner: Callable[[Callable[[str], None]], object],
) -> tuple[list[BotCall], list[ExpectedCall], list[str]]:
    """Run `runner(write)` with RecordingBot registered and observe/legal_actions logged."""
    expected: list[ExpectedCall] = []

    def logging_observe(state: BattleState, for_player: bool) -> Observation:
        """Return the real observation and log what the bot should get."""
        obs = observe(state, for_player=for_player)
        expected.append((for_player, obs, legal_actions(state)))
        return obs

    calls: list[BotCall] = []

    def make_bot(seed: int) -> RecordingBot:
        """Create a recording bot that reports into this run's call list."""
        return RecordingBot(seed, calls)

    lines: list[str] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(text_mode.AUTOMATA, "cog", make_bot)
        patch.setattr(turn_module, "observe", logging_observe)
        runner(lines.append)
    return list(calls), expected, lines


def remove_debug_lines(lines: list[str]) -> list[str]:
    """Split blocks into lines and drop the debug lines with their hand cards."""
    result: list[str] = []
    in_debug_hand = False
    for line in lines:
        for part in line.split("\n"):
            if part.startswith("[debug] Enemy hand:"):
                in_debug_hand = True
                continue
            if part.startswith("[debug]"):
                in_debug_hand = False
                continue
            if in_debug_hand and part.startswith("  "):
                continue
            in_debug_hand = False
            result.append(part)
    return result


@given(seed=st.integers(0, 3000))
@settings(max_examples=8, deadline=None)
def test_play_bot_gets_exact_observation_and_legal_action(seed: int) -> None:
    """In play the bot gets observe(state, False) and returns an action from legal."""
    player = ScriptedPlayer("last")

    def runner(write: Callable[[str], None]) -> None:
        """Play a scripted battle and forward output to the player and `write`."""

        def both(text: str) -> None:
            """Write to the scripted player and the collector."""
            player.write(text)
            write(text)

        play(seed, "cog", read_line=player.read_line, write=both)

    calls, expected, _ = run_recorded(runner)
    assert calls
    assert len(calls) == len(expected)
    for call, want in zip(calls, expected, strict=True):
        obs, legal, action = call
        for_player, want_obs, want_legal = want
        assert for_player is False
        assert obs == want_obs
        assert legal == want_legal
        assert action in legal


@given(seed=st.integers(0, 3000))
@settings(max_examples=8, deadline=None)
def test_watch_each_side_gets_its_own_observation(seed: int) -> None:
    """In watch the player bot gets observe(state, True), the enemy bot observe(state, False)."""
    calls, expected, _ = run_recorded(lambda write: watch(seed, "cog", write=write))
    assert calls
    sides = {for_player for for_player, _, _ in expected}
    assert sides == {True, False}
    for call, want in zip(calls, expected, strict=True):
        obs, legal, action = call
        _, want_obs, want_legal = want
        assert obs == want_obs
        assert legal == want_legal
        assert action in legal


@given(seed=st.integers(0, 3000))
@settings(max_examples=8, deadline=None)
def test_watch_debug_does_not_change_play_or_observations(seed: int) -> None:
    """Debug adds debug lines, keeps the other lines and the bot observations unchanged."""
    plain_calls, _, plain_lines = run_recorded(lambda write: watch(seed, "cog", write=write))
    debug_calls, _, debug_lines = run_recorded(
        lambda write: watch(seed, "cog", write=write, debug=True)
    )
    assert plain_calls == debug_calls
    assert any("[debug]" in line for line in debug_lines)
    assert not any("[debug]" in line for line in plain_lines)
    assert remove_debug_lines(debug_lines) == remove_debug_lines(plain_lines)


@given(seed=st.integers(0, 3000))
@settings(max_examples=20, deadline=None)
def test_default_view_has_no_enemy_names_or_debug_lines(seed: int) -> None:
    """The default view hides enemy names and debug lines, debug adds them."""
    state = new_battle(seed)
    default_text = format_state(state)
    debug_text = format_state(state, debug=True)
    assert "[debug]" not in default_text
    assert "[debug]" in debug_text
    hand_lines = []
    for text_line in default_text.splitlines():
        if text_line.startswith("Enemy hand:"):
            hand_lines.append(text_line)
    enemy_line = hand_lines[0]
    before_player_hand = default_text.split("Player hand:")[0]
    player_hand_names = {card.instance.card.name for card in state.player.hand}
    for card in state.enemy.hand:
        name = card.instance.card.name
        assert name not in enemy_line
        if name not in player_hand_names:
            assert name not in before_player_hand


def test_main_random_seed_is_printed_and_replayable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """A drawn seed is printed and rerunning with it gives the same output."""
    monkeypatch.setattr(text_mode.random, "randrange", lambda limit: 4321)
    main(["--watch"])
    drawn_output = capsys.readouterr().out
    main(["--watch", "--seed", "4321"])
    explicit_output = capsys.readouterr().out
    assert drawn_output.splitlines()[0] == "Seed: 4321"
    assert drawn_output == explicit_output


def snapshot_of(state: BattleState) -> tuple[object, ...]:
    """Return comparable copies of every public field of the state, with the RNG state."""
    return (
        copy.deepcopy(state.player),
        copy.deepcopy(state.enemy),
        copy.deepcopy(state.row),
        state.round,
        state.player_turn,
        state.result,
        state.rng.getstate(),
    )


@given(seed=st.integers(0, 3000), steps=st.integers(0, 6))
@settings(max_examples=25, deadline=None)
def test_format_action_does_not_change_state_or_rng(seed: int, steps: int) -> None:
    """Producing labels for every legal action leaves the state and its RNG untouched."""
    state = new_battle(seed)
    for _ in range(steps):
        if state.result != BattleResult.ONGOING:
            break
        state = advance_one_step(state, seed)
    before = snapshot_of(state)
    for action in legal_actions(state):
        format_action(action, state)
    assert snapshot_of(state) == before


@given(seed=st.integers(0, 3000), steps=st.integers(0, 6))
@settings(max_examples=25, deadline=None)
def test_action_labels_do_not_name_hidden_cards(seed: int, steps: int) -> None:
    """Labels name only cards the player can see, never enemy hand cards unseen by the player."""
    state = new_battle(seed)
    for _ in range(steps):
        if state.result != BattleResult.ONGOING:
            break
        state = advance_one_step(state, seed)
    if not state.player_turn or state.result != BattleResult.ONGOING:
        return
    visible_names = {card.instance.card.name for card in state.player.hand}
    for row_card in state.row:
        visible_names.add(row_card.card.instance.card.name)
    hidden_names = {card.instance.card.name for card in state.enemy.hand} - visible_names
    for card in state.enemy.deck:
        hidden_names.add(card.instance.card.name)
    hidden_names -= visible_names
    for action in legal_actions(state):
        label = format_action(action, state)
        for name in hidden_names:
            assert name not in label


@pytest.mark.parametrize("debug", [False, True])
@pytest.mark.parametrize("seed", [2, 5, 11])
def test_bot_observations_stay_exact_while_labels_are_built(seed: int, debug: bool) -> None:
    """In play, labels and debug text do not change what the bot observes."""
    player = ScriptedPlayer("first")

    def runner(write: Callable[[str], None]) -> None:
        """Play a scripted battle and forward output to the player and `write`."""

        def both(text: str) -> None:
            """Write to the scripted player and the collector."""
            player.write(text)
            write(text)

        play(seed, "cog", read_line=player.read_line, write=both, debug=debug)

    calls, expected, _ = run_recorded(runner)
    assert calls
    assert len(calls) == len(expected)
    for call, want in zip(calls, expected, strict=True):
        obs, legal, _ = call
        _, want_obs, want_legal = want
        assert obs == want_obs
        assert legal == want_legal


def strip_ansi(text: str) -> str:
    """Return `text` without ANSI escape codes."""
    return ANSI_CODE.sub("", text)


def run_play_colored(seed: int, color: bool, debug: bool = False) -> list[str]:
    """Play a scripted battle picking action 1 and return the written lines."""
    player = ScriptedPlayer("first")
    play(
        seed,
        "cog",
        read_line=player.read_line,
        write=player.write,
        debug=debug,
        color=color,
    )
    return player.lines


class FakeStdout:
    """Stand-in for sys.stdout that reports a fixed isatty answer."""

    def __init__(self, is_tty: bool) -> None:
        """Store the answer isatty returns."""
        self.is_tty = is_tty

    def isatty(self) -> bool:
        """Return the stored answer."""
        return self.is_tty


def vt_available() -> bool:
    """Stand-in for the VT helper: the terminal accepts escape codes."""
    return True


def vt_unavailable() -> bool:
    """Stand-in for the VT helper: the terminal refuses escape codes."""
    return False


def pretend_color_allowed(_no_color_flag: bool) -> bool:
    """Stand-in for should_use_color that always allows color."""
    return True


def pretend_color_denied(_no_color_flag: bool) -> bool:
    """Stand-in for should_use_color that always denies color."""
    return False


def test_default_output_is_plain_without_escape_characters() -> None:
    """Without the color argument play and watch print no ESC character."""
    _, play_lines = run_play(3, "first", debug=True)
    watch_lines: list[str] = []
    watch(3, "cog", write=watch_lines.append, debug=True)
    for line in play_lines + watch_lines:
        assert ESCAPE_CHAR not in line


def test_formatters_default_to_plain() -> None:
    """The formatters return plain text unless color is requested."""
    state = new_battle(7)
    card = state.player.hand[0]
    assert ESCAPE_CHAR not in format_card(card)
    assert ESCAPE_CHAR not in format_state(state, debug=True)
    assert ESCAPE_CHAR not in format_tab(Tab(Color.RED, 2))
    assert ESCAPE_CHAR not in format_colors([Color.RED, Color.BLUE])
    for action in legal_actions(state):
        assert ESCAPE_CHAR not in format_action(action, state)


def test_colored_output_stays_ascii() -> None:
    """Colored output is ASCII, so legacy consoles do not break."""
    play_lines = run_play_colored(3, True, debug=True)
    watch_lines: list[str] = []
    watch(3, "cog", write=watch_lines.append, debug=True, color=True)
    for line in play_lines + watch_lines:
        assert line.isascii()


def test_colored_labels_keep_their_text() -> None:
    """Labels such as [RED], RED +2, [RED/BLUE] and Attack! stay inside colored text."""
    state = new_battle(7)
    red_tab = format_tab(Tab(Color.RED, 2), color=True)
    two_colors = format_colors([Color.RED, Color.BLUE], color=True)
    end_turn = format_action(EndTurn(), state, color=True)
    state_text = strip_ansi(format_state(state, color=True))
    assert strip_ansi(red_tab) == "RED +2"
    assert strip_ansi("[" + two_colors + "]") == "[RED/BLUE]"
    assert strip_ansi(end_turn).startswith("Attack!")
    assert re.search(r"\[(RED|GREEN|BLUE|PURPLE|RAINBOW)", state_text)


@pytest.mark.parametrize(
    ("card_color", "code"),
    [(Color.RED, "91"), (Color.GREEN, "92"), (Color.BLUE, "94"), (Color.PURPLE, "95")],
)
def test_card_colors_use_matching_ansi_codes(card_color: Color, code: str) -> None:
    """Each card color is wrapped in its own ANSI code and a reset."""
    name = card_color.value.upper()
    painted = format_colors([card_color], color=True)
    assert painted == f"\033[{code}m{name}\033[0m"


def test_rainbow_is_painted_letter_by_letter() -> None:
    """RAINBOW gets one code per letter and still reads RAINBOW without codes."""
    painted = format_colors([Color.RAINBOW], color=True)
    codes = ANSI_CODE.findall(painted)
    start_codes = []
    for code in codes:
        if code != "\033[0m":
            start_codes.append(code)
    assert strip_ansi(painted) == "RAINBOW"
    assert len(start_codes) == len("RAINBOW")
    assert len(set(start_codes)) > 1


def test_rainbow_tab_keeps_its_label() -> None:
    """A rainbow tab reads 'RAINBOW +1' without codes and has codes with color on."""
    painted = format_tab(Tab(Color.RAINBOW, 1), color=True)
    assert strip_ansi(painted) == "RAINBOW +1"
    assert ESCAPE_CHAR in painted


def test_damage_event_marks_damage_amount() -> None:
    """The damage amount is colored and the sentence reads the same without codes."""
    event = Damage(to_player=False, amount=4, absorbed=1)
    plain = format_event(event)
    colored = format_event(event, color=True)
    assert ESCAPE_CHAR in colored
    assert strip_ansi(colored) == plain
    assert "4 damage" in plain


def test_should_use_color_false_with_no_color_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """The --no-color flag turns colors off even on a capable terminal."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr(sys, "stdout", FakeStdout(True))
    monkeypatch.setattr(text_mode, "_enable_windows_virtual_terminal", vt_available)
    assert should_use_color(True) is False


def test_should_use_color_false_with_no_color_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """A non-empty NO_COLOR variable turns colors off."""
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setattr(sys, "stdout", FakeStdout(True))
    monkeypatch.setattr(text_mode, "_enable_windows_virtual_terminal", vt_available)
    assert should_use_color(False) is False


def test_should_use_color_ignores_empty_no_color_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty NO_COLOR variable does not turn colors off."""
    monkeypatch.setenv("NO_COLOR", "")
    monkeypatch.setattr(sys, "stdout", FakeStdout(True))
    monkeypatch.setattr(text_mode, "_enable_windows_virtual_terminal", vt_available)
    assert should_use_color(False) is True


def test_should_use_color_false_when_not_a_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    """Redirected output (not a TTY) stays plain."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr(sys, "stdout", FakeStdout(False))
    monkeypatch.setattr(text_mode, "_enable_windows_virtual_terminal", vt_available)
    assert should_use_color(False) is False


def test_should_use_color_true_on_capable_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """A TTY without opt-out and with VT support gets colors."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr(sys, "stdout", FakeStdout(True))
    monkeypatch.setattr(text_mode, "_enable_windows_virtual_terminal", vt_available)
    assert should_use_color(False) is True


def test_should_use_color_false_when_vt_cannot_be_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A TTY whose VT mode cannot be enabled stays plain."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr(sys, "stdout", FakeStdout(True))
    monkeypatch.setattr(text_mode, "_enable_windows_virtual_terminal", vt_unavailable)
    assert should_use_color(False) is False


def test_virtual_terminal_helper_is_true_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """On a non-Windows platform no console setup is needed."""
    monkeypatch.setattr(sys, "platform", "linux")
    assert text_mode._enable_windows_virtual_terminal() is True


class SharedWindllGuard:
    """Stand-in for the shared ctypes.windll that fails on any use."""

    def __getattr__(self, name: str) -> object:
        """Fail the test when the shared windll object is touched."""
        raise AssertionError(f"shared windll touched: {name}")


class FakeApiFunction:
    """Fake Win32 function that accepts ctypes attributes and returns a fixed value."""

    def __init__(self, result: int) -> None:
        """Remember the value every call returns."""
        self.result = result

    def __call__(self, *args: object) -> int:
        """Return the fixed value whatever the arguments."""
        return self.result


class FakeKernel32:
    """Fake kernel32 library with a configurable GetConsoleMode result."""

    def __init__(self, console_mode_ok: bool) -> None:
        """Build the three console functions the helper uses."""
        self.GetStdHandle = FakeApiFunction(1)
        self.GetConsoleMode = FakeApiFunction(int(console_mode_ok))
        self.SetConsoleMode = FakeApiFunction(1)


def install_fake_ctypes(
    monkeypatch: pytest.MonkeyPatch, console_mode_ok: bool
) -> list[tuple[tuple, dict]]:
    """Patch text_mode.ctypes with a fake WinDLL factory and return its recorded calls."""
    calls: list[tuple[tuple, dict]] = []

    def fake_win_dll(*args: object, **kwargs: object) -> FakeKernel32:
        """Record the call and return a fake kernel32."""
        calls.append((args, kwargs))
        return FakeKernel32(console_mode_ok)

    fake_ctypes = SimpleNamespace(
        WinDLL=fake_win_dll,
        windll=SharedWindllGuard(),
        c_void_p=ctypes.c_void_p,
        c_ulong=ctypes.c_ulong,
        POINTER=ctypes.POINTER,
        byref=ctypes.byref,
    )
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(text_mode, "ctypes", fake_ctypes)
    return calls


def test_virtual_terminal_helper_is_false_when_win_dll_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On Windows a missing WinDLL means no color instead of a crash."""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(text_mode, "ctypes", SimpleNamespace())
    assert text_mode._enable_windows_virtual_terminal() is False


def test_virtual_terminal_helper_uses_private_kernel32_and_returns_true(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The helper loads its own kernel32 with last-error tracking and reports success."""
    calls = install_fake_ctypes(monkeypatch, console_mode_ok=True)
    result = text_mode._enable_windows_virtual_terminal()
    assert result is True
    assert calls == [(("kernel32",), {"use_last_error": True})]


def test_virtual_terminal_helper_is_false_when_get_console_mode_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failing GetConsoleMode means no color."""
    calls = install_fake_ctypes(monkeypatch, console_mode_ok=False)
    result = text_mode._enable_windows_virtual_terminal()
    assert result is False
    assert len(calls) == 1


def test_no_color_flag_parses() -> None:
    """--no-color sets the flag and is off by default."""
    parser = text_mode.build_parser()
    assert parser.parse_args(["--no-color"]).no_color is True
    assert parser.parse_args([]).no_color is False


def test_main_passes_color_choice_to_the_battle(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """main prints colors when should_use_color says yes and plain text when it says no."""
    monkeypatch.setattr(text_mode, "should_use_color", pretend_color_allowed)
    main(["--watch", "--seed", "3"])
    colored_output = capsys.readouterr().out
    monkeypatch.setattr(text_mode, "should_use_color", pretend_color_denied)
    main(["--watch", "--seed", "3"])
    plain_output = capsys.readouterr().out
    assert ESCAPE_CHAR in colored_output
    assert ESCAPE_CHAR not in plain_output
    assert strip_ansi(colored_output) == plain_output


def play_runner(
    seed: int, debug: bool, color: bool
) -> Callable[[Callable[[str], None]], None]:
    """Return a runner that plays a scripted battle with the given flags."""

    def runner(write: Callable[[str], None]) -> None:
        """Play a scripted battle forwarding output to the player and `write`."""
        player = ScriptedPlayer("first")

        def both(text: str) -> None:
            """Write to the scripted player and the collector."""
            player.write(text)
            write(text)

        play(seed, "cog", read_line=player.read_line, write=both, debug=debug, color=color)

    return runner


def watch_runner(
    seed: int, debug: bool, color: bool
) -> Callable[[Callable[[str], None]], None]:
    """Return a runner that watches a battle with the given flags."""

    def runner(write: Callable[[str], None]) -> None:
        """Watch a battle writing to `write`."""
        watch(seed, "cog", write=write, debug=debug, color=color)

    return runner


@given(seed=st.integers(0, 3000), debug=st.booleans())
@settings(max_examples=6, deadline=None)
def test_play_color_changes_only_the_text(seed: int, debug: bool) -> None:
    """In play, color keeps the bot calls and the stripped text equals the plain text."""
    plain_calls, _, plain_lines = run_recorded(play_runner(seed, debug, False))
    colored_calls, _, colored_lines = run_recorded(play_runner(seed, debug, True))
    stripped = []
    for line in colored_lines:
        stripped.append(strip_ansi(line))
    assert plain_calls
    assert plain_calls == colored_calls
    assert stripped == plain_lines
    assert ESCAPE_CHAR in "".join(colored_lines)


@given(seed=st.integers(0, 3000), debug=st.booleans())
@settings(max_examples=6, deadline=None)
def test_watch_color_changes_only_the_text(seed: int, debug: bool) -> None:
    """In watch, color keeps the bot calls and the stripped text equals the plain text."""
    plain_calls, _, plain_lines = run_recorded(watch_runner(seed, debug, False))
    colored_calls, _, colored_lines = run_recorded(watch_runner(seed, debug, True))
    stripped = []
    for line in colored_lines:
        stripped.append(strip_ansi(line))
    assert plain_calls
    assert plain_calls == colored_calls
    assert stripped == plain_lines
    assert ESCAPE_CHAR in "".join(colored_lines)


@pytest.mark.parametrize("bad_value", ["0", "-5", "abc", "1.5"])
@pytest.mark.parametrize("flag", ["--player-hp", "--enemy-hp"])
def test_hp_flags_reject_non_positive_or_non_integer_values(flag: str, bad_value: str) -> None:
    """A zero, negative, text or fractional HP value ends the parser with exit code 2."""
    parser = text_mode.build_parser()
    with pytest.raises(SystemExit) as exit_info:
        parser.parse_args([flag, bad_value])
    assert exit_info.value.code == 2


def test_hp_flags_parse_positive_integers_and_default_to_none() -> None:
    """The HP flags give ints when set and None when missing."""
    parser = text_mode.build_parser()
    args = parser.parse_args(["--player-hp", "12", "--enemy-hp", "34"])
    assert (args.player_hp, args.enemy_hp) == (12, 34)
    defaults = parser.parse_args([])
    assert (defaults.player_hp, defaults.enemy_hp) == (None, None)


@pytest.mark.parametrize(
    ("argv", "expected_hp"),
    [
        (["--watch"], (30, 30)),
        ([], (50, 30)),
        (["--watch", "--player-hp", "50", "--enemy-hp", "30"], (50, 30)),
        (["--watch", "--enemy-hp", "10"], (30, 10)),
        (["--player-hp", "20", "--enemy-hp", "40"], (20, 40)),
        (["--player-hp", "20"], (20, 30)),
    ],
)
def test_main_starts_the_battle_with_mode_default_or_given_hp(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    argv: list[str],
    expected_hp: tuple[int, int],
) -> None:
    """main builds the battle with play 50/30, watch 30/30, and flags override both modes."""
    created: list[BattleState] = []
    real_new_battle = text_mode.new_battle

    def spy_new_battle(seed: int, player_hp: int, enemy_hp: int) -> BattleState:
        """Record the created battle and return it."""
        state = real_new_battle(seed, player_hp, enemy_hp)
        created.append(state)
        return state

    monkeypatch.setattr(text_mode, "new_battle", spy_new_battle)
    monkeypatch.setattr("sys.stdin", io.StringIO("q\n"))
    main(argv + ["--seed", "3"])
    capsys.readouterr()
    assert len(created) == 1
    assert (created[0].player.max_hp, created[0].enemy.max_hp) == expected_hp


def test_watch_with_old_hp_gives_the_player_side_the_old_head_start() -> None:
    """watch with 50/30 HP lets the player side win for a range of seeds."""
    results = set()
    for seed in range(10):
        results.add(watch(seed, "cog", write=lambda text: None, player_hp=50, enemy_hp=30))
    assert results == {BattleResult.WON}


def test_watch_with_equal_default_hp_lets_both_sides_win() -> None:
    """With the equal watch default HP both WON and LOST occur across a fixed seed range."""
    results = set()
    for seed in range(12):
        results.add(watch(seed, "cog", write=lambda text: None))
    assert {BattleResult.WON, BattleResult.LOST} <= results


@pytest.mark.parametrize("argv", [["--watch", "--seed", "1"], ["--seed", "1"]])
def test_keyboard_interrupt_returns_130_without_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, argv: list[str]
) -> None:
    """Ctrl+C in watch or play prints Interrupted. to stderr and returns 130, no traceback."""

    def interrupted(*args: object, **kwargs: object) -> BattleResult:
        """Stand-in for play and watch that simulates Ctrl+C."""
        raise KeyboardInterrupt

    monkeypatch.setattr(text_mode, "play", interrupted)
    monkeypatch.setattr(text_mode, "watch", interrupted)
    exit_code = main(argv)
    captured = capsys.readouterr()
    assert exit_code == 130
    assert "Interrupted." in captured.err
    assert "Interrupted." not in captured.out
    assert "Traceback" not in captured.out + captured.err


def test_keyboard_interrupt_while_reading_input_returns_130(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Ctrl+C while play waits for input ends with code 130 and Interrupted. on stderr."""

    class InterruptedStdin:
        """Standard input stand-in whose read simulates Ctrl+C."""

        def readline(self) -> str:
            """Raise KeyboardInterrupt like Ctrl+C at the prompt."""
            raise KeyboardInterrupt

    monkeypatch.setattr("sys.stdin", InterruptedStdin())
    exit_code = main(["--seed", "2"])
    captured = capsys.readouterr()
    assert exit_code == 130
    assert "Interrupted." in captured.err
    assert "Interrupted." not in captured.out
    assert "Traceback" not in captured.out + captured.err


CUSTOM_HP = (20, 40)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_play_with_custom_hp_is_deterministic(seed: int) -> None:
    """Two scripted play runs with 20/40 HP give the same result and lines."""
    player_hp, enemy_hp = CUSTOM_HP
    outcomes = []
    for _ in range(2):
        player = ScriptedPlayer("first")
        result = play(
            seed,
            "cog",
            read_line=player.read_line,
            write=player.write,
            player_hp=player_hp,
            enemy_hp=enemy_hp,
        )
        outcomes.append((result, player.lines))
    assert outcomes[0] == outcomes[1]
    first_lines = outcomes[0][1]
    assert f"Player: HP {player_hp}/{player_hp}" in "\n".join(first_lines)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_watch_with_custom_hp_is_deterministic(seed: int) -> None:
    """Two watch runs with 20/40 HP give the same result and lines."""
    player_hp, enemy_hp = CUSTOM_HP
    outcomes = []
    for _ in range(2):
        lines: list[str] = []
        result = watch(seed, "cog", write=lines.append, player_hp=player_hp, enemy_hp=enemy_hp)
        outcomes.append((result, lines))
    assert outcomes[0] == outcomes[1]


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_play_with_custom_hp_gives_the_bot_exact_observations(seed: int) -> None:
    """In play with 20/40 HP the bot gets observe(state, False) and a legal action."""
    player_hp, enemy_hp = CUSTOM_HP

    def runner(write: Callable[[str], None]) -> None:
        """Play a scripted battle with custom HP, forwarding output to `write`."""
        player = ScriptedPlayer("last")

        def both(text: str) -> None:
            """Write to the scripted player and the collector."""
            player.write(text)
            write(text)

        play(
            seed,
            "cog",
            read_line=player.read_line,
            write=both,
            player_hp=player_hp,
            enemy_hp=enemy_hp,
        )

    calls, expected, _ = run_recorded(runner)
    assert calls
    assert len(calls) == len(expected)
    start_obs = observe(new_battle(seed, player_hp=player_hp, enemy_hp=enemy_hp), for_player=False)
    assert (start_obs.opponent.hp, start_obs.opponent.max_hp) == (player_hp, player_hp)
    assert (start_obs.me.hp, start_obs.me.max_hp) == (enemy_hp, enemy_hp)
    for call, want in zip(calls, expected, strict=True):
        obs, legal, action = call
        for_player, want_obs, want_legal = want
        assert for_player is False
        assert obs.me.max_hp == enemy_hp
        assert obs.opponent.max_hp == player_hp
        assert 0 <= obs.me.hp <= obs.me.max_hp
        assert 0 <= obs.opponent.hp <= obs.opponent.max_hp
        assert obs == want_obs
        assert legal == want_legal
        assert action in legal


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_watch_with_custom_hp_gives_each_side_its_own_observation(seed: int) -> None:
    """In watch with 20/40 HP each bot gets observe(state, its side) and a legal action."""
    player_hp, enemy_hp = CUSTOM_HP

    def runner(write: Callable[[str], None]) -> None:
        """Watch a battle with custom HP, writing to `write`."""
        watch(seed, "cog", write=write, player_hp=player_hp, enemy_hp=enemy_hp)

    calls, expected, _ = run_recorded(runner)
    assert calls
    sides = {for_player for for_player, _, _ in expected}
    assert sides == {True, False}
    first_by_side: dict[bool, Observation] = {}
    for (obs, _, _), (for_player, _, _) in zip(calls, expected, strict=True):
        first_by_side.setdefault(for_player, obs)
    player_obs = first_by_side[True]
    enemy_obs = first_by_side[False]
    assert (player_obs.me.hp, player_obs.me.max_hp) == (player_hp, player_hp)
    assert (player_obs.opponent.max_hp) == enemy_hp
    assert (enemy_obs.me.max_hp, enemy_obs.opponent.max_hp) == (enemy_hp, player_hp)
    for call, want in zip(calls, expected, strict=True):
        obs, legal, action = call
        _, want_obs, want_legal = want
        assert obs == want_obs
        assert legal == want_legal
        assert action in legal
