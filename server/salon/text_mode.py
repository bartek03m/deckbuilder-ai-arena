"""Text mode: play a whole battle in the terminal against an automaton.

Run from the server folder with `python -m salon.text_mode --automaton cog --seed 7`.
Add `--watch` to let two automata play each other and `--debug` to print the full state.
`--player-hp` and `--enemy-hp` set the starting HP of each side.
`--log-dir` saves the battle as a JSONL file in the given folder.
Colors are ANSI escape codes added around the text labels; `--no-color` turns them off.
This module never imports gRPC code. It only formats text and calls the engine.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import random
import sys
import uuid
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path

from salon.arena import positive_int
from salon.automata.interface import Action, EndTurn, PlayCard
from salon.automata.registry import AUTOMATA, UnknownAutomatonError, create_automaton
from salon.cards import CardDef, Color, Tab, load_deck
from salon.engine.apply import apply
from salon.engine.battle import create_battle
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
    TurnStarted,
    CardReturned,
)
from salon.engine.observation import observe
from salon.engine.rules import legal_actions, play_preview
from salon.engine.state import BattleResult, BattleState, DamageSource, GameCard, SideState
from salon.engine.turn import automaton_turn
from salon.game_log import HUMAN_NAME, GameLog, LoggedSide

DECK_ID = "starter"
PLAYER_HP = 50
ENEMY_HP = 30
WATCH_HP = 30  # both sides start with equal HP in watch mode; the player side still moves first
MAX_WATCH_ROUNDS = 200  # stops an automaton vs automaton battle that never ends
INTERRUPTED_EXIT_CODE = 130  # 128 + SIGINT, the usual shell exit code after Ctrl+C
MAX_SEED = 2**31 - 1
MAX_CHOICE_DIGITS = 6  # longer input cannot be a valid action number
SIDE_LABEL_WIDTH = 6
QUIT_WORDS = ("q", "quit", "exit")
PROMPT = "> "

RESET_CODE = "\033[0m"
ATTACK_STYLE = "1;33"
CARD_COLOR_STYLES: dict[Color, str] = {
    Color.RED: "91",
    Color.GREEN: "92",
    Color.BLUE: "94",
    Color.PURPLE: "95",
}
RAINBOW_STYLES = ("91", "93", "92", "96", "94", "95")
STD_OUTPUT_HANDLE = -11
ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004

ReadLine = Callable[[str], str]
Write = Callable[[str], None]


def _paint(text: str, style: str, color: bool) -> str:
    """Wrap `text` in an ANSI style when `color` is on, else return it unchanged."""
    if not color:
        return text
    return f"\033[{style}m{text}{RESET_CODE}"


def _paint_rainbow(text: str) -> str:
    """Paint each letter of `text` with the next rainbow style."""
    parts = []
    for index, letter in enumerate(text):
        style = RAINBOW_STYLES[index % len(RAINBOW_STYLES)]
        parts.append(_paint(letter, style, True))
    return "".join(parts)


def _paint_card_color(text: str, card_color: Color, color: bool) -> str:
    """Paint `text` in the terminal color that matches a card color."""
    if not color:
        return text
    if card_color == Color.RAINBOW:
        return _paint_rainbow(text)
    return _paint(text, CARD_COLOR_STYLES[card_color], True)


def format_colors(colors: Iterable[Color], color: bool = False) -> str:
    """Return color names such as 'RED' or 'RED/BLUE', each painted when `color` is on."""
    names = []
    for card_color in colors:
        names.append(_paint_card_color(card_color.value.upper(), card_color, color))
    return "/".join(names)


def format_tab(tab: Tab, color: bool = False) -> str:
    """Return a tab as 'RED +2', painted in the tab color when `color` is on."""
    return _paint_card_color(f"{tab.color.value.upper()} +{tab.value}", tab.color, color)


def format_effects(definition: CardDef) -> str:
    """Return the non-zero card effects, or 'no effects'."""
    parts = []
    if definition.damage:
        parts.append(f"damage {definition.damage}")
    if definition.shield:
        parts.append(f"shield {definition.shield}")
    if definition.draw:
        parts.append(f"draw {definition.draw}")
    if not parts:
        return "no effects"
    return ", ".join(parts)


def format_card(card: GameCard, color: bool = False) -> str:
    """Return one line with the card name, colors, cost, effects and tabs."""
    definition = card.instance.card
    tabs = ", ".join(format_tab(tab, color) for tab in card.instance.tabs)
    if not tabs:
        tabs = "none"
    colors = format_colors(definition.colors, color)
    return f"{definition.name} [{colors}] cost {definition.cost} | {format_effects(definition)} | tabs: {tabs}"


def _side_name(is_player: bool) -> str:
    """Return the label used in text for one side."""
    if is_player:
        return "Player"
    return "Enemy"


def _format_side(label: str, side: SideState) -> str:
    """Return the public numbers of one side in one line."""
    return (
        f"{label:<{SIDE_LABEL_WIDTH}}: HP {side.hp}/{side.max_hp}  Shield {side.shield}"
        f"  Energy {side.energy}  Deck {side.deck_count}  Discard {side.discard_count}"
    )


def _format_row(state: BattleState, color: bool) -> list[str]:
    """Return the lines describing the current row and its connections."""
    if not state.row:
        return ["Row: empty"]
    lines = ["Row:"]
    for position, row_card in enumerate(state.row, start=1):
        line = f"  {position}. {format_card(row_card.card, color)}"
        if row_card.tab is not None:
            line += f"  (connected via {format_tab(row_card.tab, color)})"
        lines.append(line)
    return lines


def _format_debug(state: BattleState, color: bool) -> list[str]:
    """Return the hidden information: the enemy hand and both deck orders."""
    lines = ["[debug] Enemy hand:"]
    for card in state.enemy.hand:
        lines.append(f"  {format_card(card, color)}")
    for label, side in (("Enemy", state.enemy), ("Player", state.player)):
        top_first = [card.instance.card.name for card in reversed(side.deck)]
        lines.append(f"[debug] {label} deck, top first: {', '.join(top_first)}")
    return lines


def format_state(state: BattleState, debug: bool = False, color: bool = False) -> str:
    """Return the player's view of the battle.

    The enemy hand is shown only as card-back colors. With `debug` the full state
    follows: the enemy hand with names and values and both deck orders.
    With `color` the color labels carry ANSI codes.
    """
    turn = _side_name(state.player_turn)
    lines = [
        f"--- Round {state.round}, {turn} turn ---",
        _format_side("Player", state.player),
        _format_side("Enemy", state.enemy),
    ]
    backs = []
    for card in state.enemy.hand:
        backs.append("[" + format_colors(card.instance.card.colors, color) + "]")
    lines.append("Enemy hand: " + " ".join(backs))
    lines.append("Player hand:")
    for card in state.player.hand:
        lines.append(f"  {format_card(card, color)}")
    lines.extend(_format_row(state, color))
    if debug:
        lines.extend(_format_debug(state, color))
    return "\n".join(lines)


def _find_card(state: BattleState, card_uid: int) -> GameCard:
    """Return the card with this uid from the hand of the side on turn."""
    for card in state.active_side.hand:
        if card.uid == card_uid:
            return card
    raise ValueError(f"card {card_uid} is not in the hand")


def _action_card_label(card: GameCard, color: bool) -> str:
    """Return the card name with its tabs, so copies of one card can be told apart."""
    tabs = ", ".join(format_tab(tab, color) for tab in card.instance.tabs)
    if not tabs:
        return card.instance.card.name
    return f"{card.instance.card.name} (tabs: {tabs})"


def format_action(action: Action, state: BattleState, color: bool = False) -> str:
    """Return a one-line description of an action in the given state."""
    if isinstance(action, EndTurn):
        attack = _paint("Attack!", ATTACK_STYLE, color)
        return f"{attack} (resolve the row and end the turn)"
    card = _find_card(state, action.card_uid)
    spent, tab = play_preview(state, action)
    text = f"Play {_action_card_label(card, color)} for {spent} energy"
    if tab is not None:
        return f"{text} (connect, activates tab {format_tab(tab, color)})"
    if state.row:
        return f"{text} (start a new chain)"
    return text


def format_event(event: Event, color: bool = False) -> str:
    """Return a readable sentence for one engine event."""
    if isinstance(event, CardPlayed):
        return f"{_side_name(event.by_player)} played {format_card(event.card, color)}"
    if isinstance(event, TabActivated):
        return f"Tab activated: {format_tab(event.tab, color)}"
    if isinstance(event, Damage):
        if event.source == DamageSource.SUDDEN_DEATH:
            loss = _paint(f"{event.amount} HP", ATTACK_STYLE, color)
            return f"{_side_name(event.to_player)} loses {loss} to sudden death, HP {event.hp}"
        damage = _paint(f"{event.amount} damage", ATTACK_STYLE, color)
        return (f"{_side_name(event.to_player)} takes {damage} "
        f"({event.absorbed} absorbed by shield), HP {event.hp}, shield {event.shield}")
    if isinstance(event, ShieldChanged):
        return f"{_side_name(event.player)} shield is now {event.value}"
    if isinstance(event, CardsDrawn):
        return f"{_side_name(event.player)} drew {_count_cards(event.count)}"
    if isinstance(event, EnergyChanged):
        return f"{_side_name(event.player)} energy is now {event.value}"
    if isinstance(event, CardsDiscarded):
        return f"{_side_name(event.player)} discarded {_count_cards(len(event.card_uids))}"
    if isinstance(event, CardReturned):
        return f"{_side_name(event.player)} took back {format_card(event.card, color)}, energy is now {event.energy}"
    if isinstance(event, BattleEnded):
        return f"Battle ended: {event.result.value}"
    if isinstance(event, TurnStarted):
        return f"{_side_name(event.player)} turn starts (round {event.round})"
    raise TypeError(f"unknown event: {event!r}")


def _count_cards(count: int) -> str:
    """Return '1 card' or 'N cards'."""
    if count == 1:
        return "1 card"
    return f"{count} cards"


def _write_events(events: list[Event], write: Write, color: bool) -> None:
    """Write every event on its own indented line."""
    for event in events:
        write(f"  {format_event(event, color)}")


def new_battle(seed: int, player_hp: int = PLAYER_HP, enemy_hp: int = ENEMY_HP) -> BattleState:
    """Create a battle on the starter deck, by default with the same setup as the gRPC server."""
    return create_battle(seed, load_deck(DECK_ID), load_deck(DECK_ID), player_hp=player_hp, enemy_hp=enemy_hp)


def _open_log(
    log_dir: Path | None, automaton_name: str, seed: int, player: LoggedSide, enemy: LoggedSide
) -> AbstractContextManager[GameLog | None]:
    """Start a log file for a new battle; without `log_dir` the context gives None.

    A person can play the same seed differently every time, so the name ends with a random part.
    """
    if log_dir is None:
        return nullcontext()
    unique = uuid.uuid4().hex[:8]
    log = GameLog(log_dir / f"text_{automaton_name}_seed{seed}_{unique}.jsonl")
    log.write_start(seed, player, enemy)
    return log


def _parse_choice(text: str, count: int) -> int | None:
    """Return the zero-based index for a typed number from 1 to `count`, else None."""
    if not text.isdecimal() or len(text) > MAX_CHOICE_DIGITS:
        return None
    number = int(text)
    if 1 <= number <= count:
        return number - 1
    return None


def ask_action(state: BattleState, read_line: ReadLine, write: Write, color: bool = False) -> Action | None:
    """Show the numbered legal actions and read one choice.

    Asks again on bad input. Returns None when the player quits or the input ends.
    """
    actions = legal_actions(state)
    for number, action in enumerate(actions, start=1):
        write(f"  {number}. {format_action(action, state, color)}")
    while True:
        try:
            line = read_line(PROMPT)
        except EOFError:
            return None
        text = line.strip().lower()
        if text in QUIT_WORDS:
            return None
        index = _parse_choice(text, len(actions))
        if index is not None:
            return actions[index]
        write(f"Enter a number from 1 to {len(actions)}, or q to quit.")


def _write_result(result: BattleResult, write: Write) -> None:
    """Write the final message of a finished battle."""
    if result == BattleResult.WON:
        write("You won the battle!")
    elif result == BattleResult.LOST:
        write("You lost the battle.")


def play(
    seed: int,
    automaton_name: str,
    read_line: ReadLine = input,
    write: Write = print,
    debug: bool = False,
    color: bool = False,
    player_hp: int = PLAYER_HP,
    enemy_hp: int = ENEMY_HP,
    log_dir: Path | None = None,
) -> BattleResult:
    """Play a battle against an automaton.

    `read_line` is called with a prompt string and returns one line (like `input`).
    `color` adds ANSI codes to the printed text and never changes what the automaton sees.
    `player_hp` and `enemy_hp` set the starting health of the two sides.
    `log_dir` is the folder for the log of this battle, None writes no log.
    Returns the result, which is ONGOING when the player quit or the input ended.
    """
    bot = create_automaton(automaton_name, seed)
    state = new_battle(seed, player_hp, enemy_hp)
    write(f"Seed: {seed}")
    write(f"Battle against {bot.name}. Type a number to act, q to quit.")
    player = LoggedSide(HUMAN_NAME, player_hp, load_deck(DECK_ID))
    enemy = LoggedSide(bot.name, enemy_hp, load_deck(DECK_ID))
    with _open_log(log_dir, automaton_name, seed, player, enemy) as log:
        on_action = None
        if log is not None:
            on_action = log.write_action
        while state.result == BattleResult.ONGOING:
            write(format_state(state, debug, color))
            action = ask_action(state, read_line, write, color)
            if action is None:
                write("You left the battle.")
                return state.result
            before = state
            state, events = apply(before, action)
            if on_action is not None:
                on_action(True, observe(before, for_player=True), action, events)
            _write_events(events, write, color)
            if state.result == BattleResult.ONGOING and not state.player_turn:
                write(f"--- {bot.name} plays ---")
                state, events = automaton_turn(state, bot, on_action=on_action)
                _write_events(events, write, color)
        if log is not None:
            log.write_end(state.result, state.round)
    _write_result(state.result, write)
    return state.result


def watch(
    seed: int,
    automaton_name: str,
    write: Write = print,
    debug: bool = False,
    color: bool = False,
    player_hp: int = WATCH_HP,
    enemy_hp: int = WATCH_HP,
    log_dir: Path | None = None,
) -> BattleResult:
    """Let two automata of the same kind play each other, one per side.

    Each automaton sees only its own `Observation`. `debug` and `color` change the printed
    text only. `player_hp` and `enemy_hp` set the starting health, equal by default.
    `log_dir` is the folder for the log of this battle, None writes no log.
    Returns ONGOING if the battle was stopped at MAX_WATCH_ROUNDS.
    """
    enemy_bot = create_automaton(automaton_name, seed)
    player_bot = create_automaton(automaton_name, seed + 1)
    state = new_battle(seed, player_hp, enemy_hp)
    write(f"Seed: {seed}")
    write(f"Watching {player_bot.name} (player) against {enemy_bot.name} (enemy).")
    player = LoggedSide(player_bot.name, player_hp, load_deck(DECK_ID))
    enemy = LoggedSide(enemy_bot.name, enemy_hp, load_deck(DECK_ID))
    with _open_log(log_dir, automaton_name, seed, player, enemy) as log:
        on_action = None
        if log is not None:
            on_action = log.write_action
        while state.result == BattleResult.ONGOING and state.round <= MAX_WATCH_ROUNDS:
            write(format_state(state, debug, color))
            for_player = state.player_turn
            bot = enemy_bot
            if for_player:
                bot = player_bot
            state, events = automaton_turn(state, bot, for_player=for_player, on_action=on_action)
            _write_events(events, write, color)
        if log is not None:
            rounds = state.round
            if state.result == BattleResult.ONGOING:
                rounds = MAX_WATCH_ROUNDS
            log.write_end(state.result, rounds)
    if state.result == BattleResult.ONGOING:
        write(f"Stopped after {MAX_WATCH_ROUNDS} rounds.")
    else:
        write(f"Battle over: the player side {state.result.value}.")
    return state.result


def build_parser() -> argparse.ArgumentParser:
    """Create the command line parser."""
    parser = argparse.ArgumentParser(
        prog="python -m salon.text_mode",
        description="Play a battle in the terminal against an automaton.",
    )
    parser.add_argument("--automaton", default="cog", help=f"automaton name ({', '.join(sorted(AUTOMATA))})")
    parser.add_argument("--seed", type=int, default=None, help="battle seed (random and printed if missing)")
    parser.add_argument("--watch", action="store_true", help="two automata play each other, no input needed")
    parser.add_argument("--debug", action="store_true", help="print the full state, including the enemy hand")
    parser.add_argument("--no-color", action="store_true", help="plain text without terminal colors")
    parser.add_argument(
        "--player-hp",
        type=positive_int,
        default=None,
        help=f"player starting HP (default {PLAYER_HP}, or {WATCH_HP} with --watch)",
    )
    parser.add_argument(
        "--enemy-hp",
        type=positive_int,
        default=None,
        help=f"enemy starting HP (default {ENEMY_HP}, or {WATCH_HP} with --watch)",
    )
    parser.add_argument("--log-dir", type=Path, help="save the battle as JSONL in this folder")
    return parser


def _enable_windows_virtual_terminal() -> bool:
    """Turn on ANSI escape code support in the Windows console and return True on success."""
    if sys.platform != "win32":
        return True
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetStdHandle.restype = ctypes.c_void_p
        kernel32.GetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        kernel32.SetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        handle = kernel32.GetStdHandle(STD_OUTPUT_HANDLE)
        mode = ctypes.c_ulong()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        new_mode = mode.value | ENABLE_VIRTUAL_TERMINAL_PROCESSING
        return bool(kernel32.SetConsoleMode(handle, new_mode))
    except (AttributeError, OSError):
        return False


def should_use_color(no_color_flag: bool) -> bool:
    """Return True when stdout is a terminal that can show colors and nobody opted out."""
    if no_color_flag or os.environ.get("NO_COLOR"):
        return False
    if not sys.stdout.isatty():
        return False
    return _enable_windows_virtual_terminal()


def _hp_or_default(value: int | None, default: int) -> int:
    """Return the HP given on the command line, or `default` when the flag was missing."""
    if value is None:
        return default
    return value


def main(argv: list[str] | None = None) -> int:
    """Run the text mode and return the process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    seed = args.seed
    if seed is None:
        seed = random.randrange(MAX_SEED)
    color = should_use_color(args.no_color)
    try:
        if args.watch:
            player_hp = _hp_or_default(args.player_hp, WATCH_HP)
            enemy_hp = _hp_or_default(args.enemy_hp, WATCH_HP)
            watch(
                seed,
                args.automaton,
                debug=args.debug,
                color=color,
                player_hp=player_hp,
                enemy_hp=enemy_hp,
                log_dir=args.log_dir,
            )
        else:
            player_hp = _hp_or_default(args.player_hp, PLAYER_HP)
            enemy_hp = _hp_or_default(args.enemy_hp, ENEMY_HP)
            play(
                seed,
                args.automaton,
                debug=args.debug,
                color=color,
                player_hp=player_hp,
                enemy_hp=enemy_hp,
                log_dir=args.log_dir,
            )
    except UnknownAutomatonError as error:
        parser.error(str(error))
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return INTERRUPTED_EXIT_CODE
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
