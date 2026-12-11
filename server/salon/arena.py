"""Arena: play many battles between two automata without graphics and print a summary.

Run from the server folder with `python -m salon.arena --a cog --b cog --games 1000 --seed 0`.
Sides swap every battle. Both sides use the same deck and start with the same HP.
"""

from __future__ import annotations

import argparse
import random
from dataclasses import dataclass

from salon.automata.registry import AUTOMATA, UnknownAutomatonError, create_automaton
from salon.cards import CardInstance, load_deck
from salon.engine.battle import create_battle
from salon.engine.state import BattleResult
from salon.engine.turn import automaton_turn


DECK_ID = "starter"
ARENA_HP = 30
MAX_ROUNDS = 200  # a battle still going after this many rounds counts as a stalemate
MAX_SEED = 2**31 - 1


@dataclass(frozen=True)
class ArenaReport:
    """Summary of a series of battles between automata A and B."""

    games: int
    a_wins: int
    b_wins: int
    draws: int
    a_wins_as_player: int
    a_wins_as_enemy: int
    total_rounds: int

    @property
    def average_rounds(self) -> float:
        """Average number of rounds per battle."""
        return self.total_rounds / self.games

    @property
    def stalemate_percent(self) -> float:
        """Percent of battles stopped at MAX_ROUNDS."""
        return 100 * self.draws / self.games


def play_battle(
    name_a: str,
    name_b: str,
    a_is_player: bool,
    battle_seed: int,
    seed_a: int,
    seed_b: int,
    deck: list[CardInstance]
) -> tuple[BattleResult, int]:
    """Play one battle and return the result for the player side and the number of rounds.

    Both sides use `deck`, which the caller loads once for a whole series.
    """
    bot_a = create_automaton(name_a, seed_a)
    bot_b = create_automaton(name_b, seed_b)
    if a_is_player:
        player_bot, enemy_bot = bot_a, bot_b
    else:
        player_bot, enemy_bot = bot_b, bot_a
    state = create_battle(battle_seed, deck, deck, player_hp=ARENA_HP, enemy_hp=ARENA_HP)
    while state.result == BattleResult.ONGOING and state.round <= MAX_ROUNDS:
        for_player = state.player_turn
        bot = enemy_bot
        if for_player:
            bot = player_bot
        state, _ = automaton_turn(state, bot, for_player=for_player)
    return state.result, min(state.round, MAX_ROUNDS)


def run_arena(name_a: str, name_b: str, games: int, seed: int) -> ArenaReport:
    """Play `games` battles between A and B, swapping sides every battle.

    Battles go in pairs that share one deal (the same battle seed): A plays the player
    side in the first battle of a pair and the enemy side in the second, so luck of the
    deal cancels out. All seeds come from one `random.Random(seed)`, so the same
    arguments always give the same report.
    With an odd number of games the last battle has no pair, so A plays the player
    side once more than the enemy side.

    Raises:
        ValueError: If `games` is not greater than zero.
    """
    if games <= 0:
        raise ValueError(f"games must be greater than 0, got {games}")
    deck = load_deck(DECK_ID)
    rng = random.Random(seed)
    a_wins = 0
    b_wins = 0
    draws = 0
    a_wins_as_player = 0
    a_wins_as_enemy = 0
    total_rounds = 0
    battle_seed = 0
    for index in range(games):
        a_is_player = index % 2 == 0
        if a_is_player:
            battle_seed = rng.randint(0, MAX_SEED)
        seed_a = rng.randint(0, MAX_SEED)
        seed_b = rng.randint(0, MAX_SEED)
        result, rounds = play_battle(
            name_a, name_b, a_is_player, battle_seed, seed_a, seed_b, deck
        )
        total_rounds += rounds
        if result == BattleResult.ONGOING:
            draws += 1
        elif (result == BattleResult.WON) == a_is_player:
            a_wins += 1
            if a_is_player:
                a_wins_as_player += 1
            else:
                a_wins_as_enemy += 1
        else:
            b_wins += 1
    return ArenaReport(
        games, a_wins, b_wins, draws, a_wins_as_player, a_wins_as_enemy, total_rounds
    )


def format_report(report: ArenaReport, name_a: str, name_b: str, seed: int) -> str:
    """Return the arena report as text for the terminal."""
    lines = [
        f"{name_a} vs {name_b}, {report.games} battles, seed {seed}",
        (
            f"A ({name_a}) wins: {report.a_wins}   B ({name_b}) wins: {report.b_wins}"
            f"   draws: {report.draws}"
        ),
        f"A wins as player: {report.a_wins_as_player}   A wins as enemy: {report.a_wins_as_enemy}",
        f"Average rounds: {report.average_rounds:.1f}",
        f"Stalemates: {report.stalemate_percent:.1f}%",
    ]
    return "\n".join(lines)


def positive_int(text: str) -> int:
    """Parse a command line value as an integer greater than zero."""
    try:
        number = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer: '{text}'") from None
    if number <= 0:
        raise argparse.ArgumentTypeError(f"must be greater than 0, got {number}")
    return number


def build_parser() -> argparse.ArgumentParser:
    """Create the command line parser."""
    names = ", ".join(sorted(AUTOMATA))
    parser = argparse.ArgumentParser(
        prog="python -m salon.arena",
        description="Play many battles between two automata and print a summary.",
    )
    parser.add_argument("--a", default="cog", help=f"automaton A ({names})")
    parser.add_argument("--b", default="cog", help=f"automaton B ({names})")
    parser.add_argument("--games", type=positive_int, default=1000, help="number of battles")
    parser.add_argument("--seed", type=int, default=0, help="seed for the whole series")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the arena from the command line and return the process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        report = run_arena(args.a, args.b, args.games, args.seed)
    except UnknownAutomatonError as error:
        parser.error(str(error))
    print(format_report(report, args.a, args.b, args.seed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
