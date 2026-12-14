"""gRPC service: one battle session played on the rules engine against Cog."""

import uuid
from pathlib import Path

import grpc

from salon_proto import game_pb2 as pb
from salon_proto import game_pb2_grpc as rpc

from salon.automata.cog import Cog
from salon.automata.interface import Action, EndTurn, PlayCard
from salon.cards import load_deck
from salon.engine.apply import apply, undo_last_card
from salon.engine.battle import create_battle
from salon.engine.events import Event
from salon.engine.observation import observe
from salon.engine.rules import legal_actions, can_undo
from salon.engine.state import BattleResult
from salon.engine.turn import automaton_turn
from salon.game_log import HUMAN_NAME, GameLog, LoggedSide
from salon.grpc_server import convert

PLAYER_DECK = "starter"
ENEMY_DECK = "starter"


class Game(rpc.GameServicer):
    """One session: a battle against Cog, saved to `log_dir` when it is given."""

    def __init__(self, player_hp: int = 50, enemy_hp: int = 30, log_dir: Path | None = None):
        """Set up a session without a battle; StartRun creates it."""
        self.session_id = str(uuid.uuid4())
        self.player_hp = player_hp
        self.enemy_hp = enemy_hp
        self.state = None  # BattleState, created in StartRun below
        self.bot = None  # the automaton, created in StartRun below
        self.log_dir = log_dir
        self.log: GameLog | None = None  # log of the current battle, None when it is not logged
        self.battles = 0  # battles started in this session, numbers the log files

    def _state(self):
        return convert.state_to_proto(self.state)

    def _turn_result(self, events):
        return pb.TurnResult(events=convert.events_to_proto(events), state=self._state())

    def _check_session(self, request, context):
        if request.session_id != self.session_id:
            context.abort(grpc.StatusCode.NOT_FOUND, "session id does not match")

    def _check_started(self, context):
        if self.state is None:
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "call StartRun first")

    def _check_ongoing(self, context):
        if self.state.result != BattleResult.ONGOING:
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "battle is over")

    def _find_play(self, card_uid, connect, tab_color):
        """Match the client's request to exactly one legal PlayCard action, or None.

        When only one tab matches, the engine expects tab_color=None,
        so a color sent by the client is accepted then as well.
        """
        plays = [
            a
            for a in legal_actions(self.state)
            if isinstance(a, PlayCard) and a.card_uid == card_uid and a.connect == connect
        ]
        if tab_color is not None:
            plays = [a for a in plays if a.tab_color in (tab_color, None)]
        return plays[0] if len(plays) == 1 else None

    def _automaton_turn(self):
        """Let the automaton play until it is the player's turn again or the battle ends."""
        on_action = None
        if self.log is not None:
            on_action = self.log.write_action
        self.state, events = automaton_turn(self.state, self.bot, on_action=on_action)
        return events

    def _apply_player_action(self, action: Action) -> list[Event]:
        """Apply the player's action, log it and return its events."""
        before = self.state
        self.state, events = apply(before, action)
        if self.log is not None:
            self.log.write_action(True, observe(before, for_player=True), action, events)
        return events

    def _start_log(self, seed: int, player: LoggedSide, enemy: LoggedSide) -> None:
        """Close the log of the previous battle and start one for the new battle."""
        self._close_log()
        if self.log_dir is None:
            return
        self.battles += 1
        self.log = GameLog(self.log_dir / f"{self.session_id}_{self.battles:03d}.jsonl")
        self.log.write_start(seed, player, enemy)

    def _close_log(self) -> None:
        """Close the current log, if there is one."""
        if self.log is not None:
            self.log.close()
            self.log = None

    def StartRun(self, request, context):
        player_deck = load_deck(PLAYER_DECK)
        enemy_deck = load_deck(ENEMY_DECK)
        self.state = create_battle(
            request.seed,
            player_deck,
            enemy_deck,
            player_hp=self.player_hp,
            enemy_hp=self.enemy_hp,
        )
        self.bot = Cog(request.seed)
        self._start_log(
            request.seed,
            LoggedSide(HUMAN_NAME, self.player_hp, player_deck),
            LoggedSide(self.bot.name, self.enemy_hp, enemy_deck),
        )
        return pb.RunState(session_id=self.session_id, battle=self._state())

    def PlayCard(self, request, context):
        self._check_session(request, context)
        self._check_started(context)
        self._check_ongoing(context)

        if all(card.uid != request.card_uid for card in self.state.player.hand):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "no such card in hand")
        try:
            tab_color = convert.color_from_proto(request.tab_color)
        except ValueError as err:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(err))

        action = self._find_play(request.card_uid, request.connect, tab_color)
        if action is None:
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "this card cannot be played like that now")

        return self._turn_result(self._apply_player_action(action))

    def UndoCard(self, request, context):
        self._check_session(request, context)
        self._check_started(context)

        if not self.state.player_turn or not can_undo(self.state):
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "no card to take back from row")
        self.state, events = undo_last_card(self.state)
        if self.log is not None:
            self.log.write_undo(self.state.round, events)
        return self._turn_result(events)

    def EndTurn(self, request, context):
        self._check_session(request, context)
        self._check_started(context)
        self._check_ongoing(context)

        events = self._apply_player_action(EndTurn())
        events += self._automaton_turn()
        if self.log is not None and self.state.result != BattleResult.ONGOING:
            self.log.write_end(self.state.result, self.state.round)
            self._close_log()
        return self._turn_result(events)
