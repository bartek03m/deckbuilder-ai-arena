"""Engine benchmark: state copies, apply calls and whole Cog-Cog battles per second.

Run from the server folder with `python -m salon.bench`. Copies and apply calls are measured on
every state of one recorded Cog-Cog battle, from the deal to the end, so they mix early, late
and sudden death states the way a search meets them. Battles are played by the arena.
The rates depend on the machine, so the tests check what is measured, never how fast.
"""

from __future__ import annotations

import argparse
import time
from dataclasses import dataclass
from pathlib import Path

from salon.arena import ARENA_HP, DECK_ID, MAX_ROUNDS, positive_int, run_arena
from salon.automata.interface import Action
from salon.automata.registry import create_automaton
from salon.cards import load_deck
from salon.engine.apply import apply
from salon.engine.battle import create_battle
from salon.engine.observation import observe
from salon.engine.rules import legal_actions
from salon.engine.state import BattleResult, BattleState

AUTOMATON = "cog"
DEFAULT_COPIES = 20_000
DEFAULT_APPLIES = 20_000
DEFAULT_BATTLES = 200

Step = tuple[BattleState, Action]


@dataclass(frozen=True)
class Measurement:
    """How many operations of one kind ran and how many seconds they took."""

    name: str
    count: int
    seconds: float

    @property
    def per_second(self) -> float:
        """Number of operations per second."""
        return self.count / self.seconds


def record_battle(seed: int) -> list[Step]:
    """Play one Cog-Cog battle with the arena deck and HP and return each state with its action.

    The automaton on the player side gets `seed`, the one on the enemy side `seed + 1`.
    """
    deck = load_deck(DECK_ID)
    state = create_battle(seed, deck, deck, player_hp=ARENA_HP, enemy_hp=ARENA_HP)
    player_bot = create_automaton(AUTOMATON, seed)
    enemy_bot = create_automaton(AUTOMATON, seed + 1)
    steps: list[Step] = []
    while state.result == BattleResult.ONGOING and state.round <= MAX_ROUNDS:
        bot = enemy_bot
        if state.player_turn:
            bot = player_bot
        obs = observe(state, for_player=state.player_turn)
        action = bot.choose_action(obs, legal_actions(state))
        steps.append((state, action))
        state, _ = apply(state, action)
    return steps


def measure_copies(states: list[BattleState], count: int) -> Measurement:
    """Time `count` calls of `clone_state`, going through `states` in turn."""
    start = time.perf_counter()
    for index in range(count):
        states[index % len(states)].clone_state()
    return Measurement("state copies", count, time.perf_counter() - start)


def measure_applies(steps: list[Step], count: int) -> Measurement:
    """Time `count` calls of `apply`, going through the recorded states and actions in turn."""
    start = time.perf_counter()
    for index in range(count):
        state, action = steps[index % len(steps)]
        apply(state, action)
    return Measurement("apply calls", count, time.perf_counter() - start)


def measure_battles(count: int, seed: int, log_dir: Path | None = None) -> Measurement:
    """Time `count` whole Cog-Cog battles played by the arena.

    With `log_dir` the battles are saved there, so the time includes writing the logs.
    """
    start = time.perf_counter()
    run_arena(AUTOMATON, AUTOMATON, count, seed, log_dir=log_dir)
    return Measurement("Cog-Cog battles", count, time.perf_counter() - start)


def run_bench(
    copies: int, applies: int, battles: int, seed: int, log_dir: Path | None = None
) -> list[Measurement]:
    """Measure state copies, apply calls and Cog-Cog battles.

    The same counts and seed always do the same work, so runs on one machine can be compared.
    `log_dir` only affects the battles, see `measure_battles`.

    Raises:
        ValueError: If a count is not greater than zero.
    """
    for count in (copies, applies, battles):
        if count <= 0:
            raise ValueError(f"every count must be greater than 0, got {count}")
    steps = record_battle(seed)
    states = [state for state, _ in steps]
    return [
        measure_copies(states, copies),
        measure_applies(steps, applies),
        measure_battles(battles, seed, log_dir),
    ]


def format_report(measurements: list[Measurement], seed: int) -> str:
    """Return the measurements as text for the terminal, one line each."""
    lines = [f"Engine benchmark, seed {seed}"]
    for measurement in measurements:
        lines.append(
            f"{measurement.name:<16}{measurement.per_second:>10,.0f}/s"
            f"   ({measurement.count:,} in {measurement.seconds:.2f} s)"
        )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    """Create the command line parser."""
    parser = argparse.ArgumentParser(
        prog="python -m salon.bench",
        description="Measure state copies, apply calls and Cog-Cog battles per second.",
    )
    parser.add_argument(
        "--copies", type=positive_int, default=DEFAULT_COPIES, help="number of state copies"
    )
    parser.add_argument(
        "--applies", type=positive_int, default=DEFAULT_APPLIES, help="number of apply calls"
    )
    parser.add_argument(
        "--battles", type=positive_int, default=DEFAULT_BATTLES, help="number of battles"
    )
    parser.add_argument(
        "--seed", type=int, default=0, help="seed of the recorded battle and of the battles"
    )
    parser.add_argument(
        "--log-dir",
        type=Path,
        help="save the timed battles as JSONL in this folder; their time then includes writing",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the benchmark from the command line and return the process exit code."""
    args = build_parser().parse_args(argv)
    measurements = run_bench(args.copies, args.applies, args.battles, args.seed, args.log_dir)
    print(format_report(measurements, args.seed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
