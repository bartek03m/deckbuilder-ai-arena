"""Tests for the engine benchmark: what it measures and prints, never how fast it is."""

from __future__ import annotations

from pathlib import Path

import pytest

from battle_strategies import snapshot
from salon.arena import ARENA_HP, DECK_ID, ArenaReport, run_arena
from salon.automata.interface import Action
from salon.bench import (
    Measurement,
    Step,
    format_report,
    main,
    measure_applies,
    measure_copies,
    record_battle,
    run_bench,
)
from salon.cards import load_deck
from salon.engine.apply import apply
from salon.engine.battle import create_battle
from salon.engine.rules import legal_actions
from salon.engine.state import BattleResult, BattleState

SEED = 3
WRAP_AROUND_ORDER = [0, 1, 0, 1, 0]


def test_record_battle_plays_a_whole_legal_battle() -> None:
    """The recorded battle starts with a new arena deal, goes step by step and ends."""
    deck = load_deck(DECK_ID)
    state = create_battle(SEED, deck, deck, player_hp=ARENA_HP, enemy_hp=ARENA_HP)
    steps = record_battle(SEED)
    for recorded_state, action in steps:
        assert snapshot(recorded_state) == snapshot(state)
        assert action in legal_actions(recorded_state)
        state, _ = apply(recorded_state, action)
    assert state.result != BattleResult.ONGOING


def test_record_battle_is_the_same_for_the_same_seed() -> None:
    """A second recording with the same seed has the same actions."""
    first = [action for _, action in record_battle(SEED)]
    second = [action for _, action in record_battle(SEED)]
    assert second == first


def test_record_battle_stops_at_the_round_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """With a limit of one round only round 1 is recorded and the battle is left unfinished."""
    monkeypatch.setattr("salon.bench.MAX_ROUNDS", 1)
    steps = record_battle(SEED)
    for state, _ in steps:
        assert state.round == 1
    last_state, last_action = steps[-1]
    state_after, _ = apply(last_state, last_action)
    assert state_after.round == 2
    assert state_after.result == BattleResult.ONGOING


def test_measure_copies_goes_through_the_states_in_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """Copies go through the states in turn, starting again after the last, `count` times."""
    states = [state for state, _ in record_battle(SEED)[:2]]
    copied: list[int] = []

    def remember_copy(state: BattleState) -> None:
        """Remember which state is copied, without copying it."""
        copied.append(id(state))

    monkeypatch.setattr(BattleState, "clone_state", remember_copy)
    measure_copies(states, len(WRAP_AROUND_ORDER))
    assert copied == [id(states[index]) for index in WRAP_AROUND_ORDER]


def test_measure_applies_goes_through_the_steps_in_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """Apply calls go through the steps in turn, starting again after the last, `count` times."""
    steps = record_battle(SEED)[:2]
    applied: list[tuple[int, int]] = []

    def remember_apply(state: BattleState, action: Action) -> None:
        """Remember which state and action are applied, without applying them."""
        applied.append((id(state), id(action)))

    monkeypatch.setattr("salon.bench.apply", remember_apply)
    measure_applies(steps, len(WRAP_AROUND_ORDER))
    expected = [(id(steps[index][0]), id(steps[index][1])) for index in WRAP_AROUND_ORDER]
    assert applied == expected


def test_run_bench_counts_every_operation() -> None:
    """The benchmark measures exactly the requested numbers of copies, apply calls and battles."""
    measurements = run_bench(copies=30, applies=20, battles=2, seed=SEED)
    names = [measurement.name for measurement in measurements]
    counts = [measurement.count for measurement in measurements]
    assert names == ["state copies", "apply calls", "Cog-Cog battles"]
    assert counts == [30, 20, 2]


@pytest.mark.parametrize("copies, applies, battles", [(0, 1, 1), (1, 0, 1), (1, 1, -1)])
def test_run_bench_rejects_a_count_below_one(copies: int, applies: int, battles: int) -> None:
    """Every count must be greater than zero, so each rate has work to divide."""
    with pytest.raises(ValueError, match="greater than 0"):
        run_bench(copies, applies, battles, SEED)


def test_per_second_divides_the_count_by_the_time() -> None:
    """The rate of a measurement is its count divided by its seconds."""
    assert Measurement("apply calls", 300, 1.5).per_second == pytest.approx(200.0)


def test_format_report_shows_rate_count_and_time() -> None:
    """The report has a header and one line per measurement with its rate, count and time."""
    measurements = [Measurement("state copies", 1000, 0.5), Measurement("apply calls", 300, 1.5)]
    lines = format_report(measurements, 4).splitlines()
    assert lines[0] == "Engine benchmark, seed 4"
    assert lines[1].startswith("state copies")
    assert "2,000/s" in lines[1]
    assert "(1,000 in 0.50 s)" in lines[1]
    assert lines[2].startswith("apply calls")
    assert "200/s" in lines[2]
    assert "(300 in 1.50 s)" in lines[2]


def test_main_prints_three_rates(capsys: pytest.CaptureFixture[str]) -> None:
    """The command line prints the header and a rate for copies, apply calls and battles."""
    exit_code = main(["--copies", "5", "--applies", "5", "--battles", "1", "--seed", "1"])
    lines = capsys.readouterr().out.splitlines()
    assert exit_code == 0
    assert lines[0] == "Engine benchmark, seed 1"
    assert len(lines) == 4
    for line in lines[1:]:
        assert "/s" in line


def test_main_passes_the_counts_and_the_seed_on(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Each flag reaches what it sets: the recorded battle, the two loops and the arena."""
    recorded_seeds: list[int] = []
    arena_calls: list[tuple[str, str, int, int]] = []

    def remember_recording(seed: int) -> list[Step]:
        """Remember the seed and record the battle with the real function."""
        recorded_seeds.append(seed)
        return record_battle(seed)

    def remember_arena(
        name_a: str, name_b: str, games: int, seed: int, log_dir: Path | None = None
    ) -> ArenaReport:
        """Remember the arena arguments and play the battles with the real arena."""
        arena_calls.append((name_a, name_b, games, seed))
        return run_arena(name_a, name_b, games, seed)

    monkeypatch.setattr("salon.bench.record_battle", remember_recording)
    monkeypatch.setattr("salon.bench.run_arena", remember_arena)
    main(["--copies", "7", "--applies", "5", "--battles", "2", "--seed", "4"])
    lines = capsys.readouterr().out.splitlines()
    assert recorded_seeds == [4]
    assert arena_calls == [("cog", "cog", 2, 4)]
    assert lines[0] == "Engine benchmark, seed 4"
    assert "(7 in" in lines[1]
    assert "(5 in" in lines[2]
    assert "(2 in" in lines[3]


@pytest.mark.parametrize("flag", ["--copies", "--applies", "--battles"])
def test_main_rejects_a_count_below_one(flag: str, capsys: pytest.CaptureFixture[str]) -> None:
    """A count of zero is a command line error with exit code 2."""
    with pytest.raises(SystemExit) as exit_info:
        main([flag, "0"])
    assert exit_info.value.code == 2
    assert "must be greater than 0" in capsys.readouterr().err


def test_log_dir_saves_the_timed_battles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """--log-dir saves one file per timed battle; without it nothing is written."""
    monkeypatch.chdir(tmp_path)
    argv = ["--copies", "1", "--applies", "1", "--battles", "3"]
    main(argv)
    assert list(tmp_path.iterdir()) == []
    main(argv + ["--log-dir", "logs"])
    assert len(list((tmp_path / "logs").iterdir())) == 3
    assert "Cog-Cog battles" in capsys.readouterr().out
