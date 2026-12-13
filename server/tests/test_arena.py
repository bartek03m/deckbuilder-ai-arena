"""Tests for the arena: series of automaton battles, the report and the CLI."""

import json
from pathlib import Path

import pytest

from salon import arena
from salon.arena import ARENA_HP, DECK_ID, ArenaReport, format_report, main, play_battle, run_arena
from salon.automata.interface import EndTurn
from salon.cards import CardInstance, load_deck
from salon.engine.state import BattleResult
from salon.game_log import replay

ARENA_GAMES = 20


class PassiveBot:
    """Automaton that always ends its turn, so nobody ever takes damage."""

    name = "Passive"

    def __init__(self, seed: int) -> None:
        """Take a seed like every automaton; this one never uses it."""
        self.seed = seed

    def choose_action(self, obs, legal):
        """End the turn whatever the observation."""
        return EndTurn()


def fake_play_battle(result: BattleResult, rounds: int, calls: list[bool]):
    """Return a stand-in for `play_battle` that records `a_is_player` and gives a fixed result."""

    def play(name_a, name_b, a_is_player, battle_seed, seed_a, seed_b, deck, log_path=None):
        """Record which side A plays and return the fixed result."""
        calls.append(a_is_player)
        return result, rounds

    return play


@pytest.fixture(scope="module")
def cog_report() -> ArenaReport:
    """One real series of Cog vs Cog battles shared by the tests below."""
    return run_arena("cog", "cog", ARENA_GAMES, 7)


def test_same_seed_gives_same_report(cog_report: ArenaReport) -> None:
    """Running the arena again with the same seed gives an equal report."""
    assert run_arena("cog", "cog", ARENA_GAMES, 7) == cog_report


def test_results_add_up(cog_report: ArenaReport) -> None:
    """Every battle is a win for A, a win for B or a draw, and A's wins split by side."""
    assert cog_report.games == ARENA_GAMES
    assert cog_report.a_wins + cog_report.b_wins + cog_report.draws == ARENA_GAMES
    assert cog_report.a_wins_as_player + cog_report.a_wins_as_enemy == cog_report.a_wins


def test_sides_swap_every_battle(monkeypatch: pytest.MonkeyPatch) -> None:
    """A plays the player side in even battles and the enemy side in odd ones."""
    calls: list[bool] = []
    monkeypatch.setattr(arena, "play_battle", fake_play_battle(BattleResult.WON, 1, calls))
    run_arena("cog", "cog", 4, 0)
    assert calls == [True, False, True, False]


def test_player_win_counts_for_the_side_a_played(monkeypatch: pytest.MonkeyPatch) -> None:
    """When the player side always wins, A wins only the battles it played as the player."""
    monkeypatch.setattr(arena, "play_battle", fake_play_battle(BattleResult.WON, 3, []))
    report = run_arena("cog", "cog", 4, 0)
    assert report == ArenaReport(4, 2, 2, 0, 2, 0, 12)


def test_player_loss_counts_for_the_side_a_played(monkeypatch: pytest.MonkeyPatch) -> None:
    """When the player side always loses, A wins only the battles it played as the enemy."""
    monkeypatch.setattr(arena, "play_battle", fake_play_battle(BattleResult.LOST, 3, []))
    report = run_arena("cog", "cog", 4, 0)
    assert report == ArenaReport(4, 2, 2, 0, 0, 2, 12)


def test_unfinished_battles_count_as_draws(monkeypatch: pytest.MonkeyPatch) -> None:
    """A battle still ongoing at the round limit is a draw and a stalemate."""
    monkeypatch.setattr(arena, "play_battle", fake_play_battle(BattleResult.ONGOING, 200, []))
    report = run_arena("cog", "cog", 3, 0)
    assert report.draws == 3
    assert report.a_wins == 0
    assert report.b_wins == 0
    assert report.stalemate_percent == 100.0


def test_both_sides_get_the_same_deck_and_hp(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both sides start the battle with the deck given to play_battle and with ARENA_HP."""
    calls = []
    real_create_battle = arena.create_battle

    def spy(seed, player_deck, enemy_deck, **kwargs):
        """Record the decks and HP of the new battle and create it."""
        calls.append((player_deck, enemy_deck, kwargs))
        return real_create_battle(seed, player_deck, enemy_deck, **kwargs)

    monkeypatch.setattr(arena, "create_battle", spy)
    deck = load_deck(DECK_ID)
    play_battle("cog", "cog", True, 1, 2, 3, deck)
    player_deck, enemy_deck, kwargs = calls[0]
    assert player_deck is deck
    assert enemy_deck is deck
    assert kwargs == {"player_hp": ARENA_HP, "enemy_hp": ARENA_HP}


def test_play_battle_stops_at_round_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two automata that never attack are stopped after MAX_ROUNDS."""
    monkeypatch.setitem(arena.AUTOMATA, "passive", PassiveBot)
    monkeypatch.setattr(arena, "MAX_ROUNDS", 5)
    result, rounds = play_battle("passive", "passive", True, 1, 2, 3, load_deck(DECK_ID))
    assert result == BattleResult.ONGOING
    assert rounds == 5


def test_report_average_and_stalemate_percent() -> None:
    """The report computes the average rounds and the stalemate share from its counts."""
    report = ArenaReport(10, 4, 5, 1, 2, 2, 87)
    assert report.average_rounds == pytest.approx(8.7)
    assert report.stalemate_percent == pytest.approx(10.0)


def test_format_report_shows_all_numbers() -> None:
    """The text report names both automata and shows every number from the task."""
    report = ArenaReport(10, 4, 5, 1, 3, 1, 87)
    text = format_report(report, "cog", "cog", 7)
    assert "cog vs cog, 10 battles, seed 7" in text
    assert "wins: 4" in text
    assert "wins: 5" in text
    assert "draws: 1" in text
    assert "A wins as player: 3" in text
    assert "A wins as enemy: 1" in text
    assert "Average rounds: 8.7" in text
    assert "Stalemates: 10.0%" in text


def test_main_prints_report(capsys: pytest.CaptureFixture) -> None:
    """The CLI plays the series and prints the report."""
    exit_code = main(["--a", "cog", "--b", "cog", "--games", "2", "--seed", "1"])
    output = capsys.readouterr().out
    assert exit_code == 0
    assert "cog vs cog, 2 battles, seed 1" in output


def test_main_unknown_automaton_exits_with_error(capsys: pytest.CaptureFixture) -> None:
    """The CLI prints the available names and exits with code 2."""
    with pytest.raises(SystemExit) as exit_info:
        main(["--a", "nope", "--games", "1"])
    assert exit_info.value.code == 2
    assert "available: cog" in capsys.readouterr().err


def test_main_rejects_zero_games(capsys: pytest.CaptureFixture) -> None:
    """The number of battles must be greater than zero."""
    with pytest.raises(SystemExit) as exit_info:
        main(["--games", "0"])
    assert exit_info.value.code == 2
    assert "must be greater than 0" in capsys.readouterr().err


def test_each_pair_of_battles_shares_one_deal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both battles of a pair use the same battle seed, the next pair gets a new one."""
    battle_seeds: list[int] = []

    def play(name_a, name_b, a_is_player, battle_seed, seed_a, seed_b, deck, log_path=None):
        """Record the battle seed and let the player side win."""
        battle_seeds.append(battle_seed)
        return BattleResult.WON, 1

    monkeypatch.setattr(arena, "play_battle", play)
    run_arena("cog", "cog", 4, 0)
    assert battle_seeds[0] == battle_seeds[1]
    assert battle_seeds[2] == battle_seeds[3]
    assert battle_seeds[0] != battle_seeds[2]


def test_run_arena_loads_the_deck_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """A series reads the deck from disk once, not before every battle."""
    loaded: list[str] = []
    real_load_deck = arena.load_deck

    def counting_load_deck(deck_id: str) -> list[CardInstance]:
        """Remember which deck is loaded and load it."""
        loaded.append(deck_id)
        return real_load_deck(deck_id)

    monkeypatch.setattr(arena, "load_deck", counting_load_deck)
    run_arena("cog", "cog", 4, 0)
    assert loaded == [DECK_ID]


@pytest.mark.parametrize("games", [0, -1])
def test_run_arena_rejects_no_games(games: int) -> None:
    """The arena needs at least one battle, otherwise the averages would divide by zero."""
    with pytest.raises(ValueError, match="greater than 0"):
        run_arena("cog", "cog", games, 0)


def test_log_dir_writes_one_replayable_file_per_battle(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """--log-dir saves every battle so it replays to its result, and the report stays the same."""
    argv = ["--a", "cog", "--b", "custodian", "--games", "4", "--seed", "3"]
    main(argv)
    plain_report = capsys.readouterr().out
    main(argv + ["--log-dir", str(tmp_path / "logs")])
    assert capsys.readouterr().out == plain_report
    paths = sorted((tmp_path / "logs").iterdir())
    player_names = []
    for path in paths:
        lines = path.read_text(encoding="utf-8").splitlines()
        state = replay(path)
        end = {"type": "battle_end", "result": state.result.value, "rounds": state.round}
        assert json.loads(lines[-1]) == end
        assert state.result != BattleResult.ONGOING
        player_names.append(json.loads(lines[0])["player"]["name"])
    assert player_names == ["Cog", "Custodian", "Cog", "Custodian"]
