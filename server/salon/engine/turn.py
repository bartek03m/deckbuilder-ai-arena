"""Shared automaton turn loop used by the gRPC server and the text mode.

The automaton gets only its own `Observation` and the legal actions, never the full state.
"""

from collections.abc import Callable

from salon.automata.interface import Action, Automaton, Observation
from salon.engine.apply import apply
from salon.engine.events import Event
from salon.engine.observation import observe
from salon.engine.rules import legal_actions
from salon.engine.state import BattleResult, BattleState

MAX_AUTOMATON_STEPS = 100  # one automaton turn never needs this many actions

# Called with: for_player, what the automaton saw, its action, the events of that action.
OnAction = Callable[[bool, Observation, Action, list[Event]], None]


def automaton_turn(
    state: BattleState,
    bot: Automaton,
    for_player: bool = False,
    on_action: OnAction | None = None,
) -> tuple[BattleState, list[Event]]:
    """Let the automaton play until the turn passes to the other side or the battle ends.

    Args:
        state: Current battle state.
        bot: The automaton playing the side `for_player`.
        for_player: True when the automaton plays the player side.
        on_action: Called after every action, for example to log it.

    Returns:
        The new state and all events produced by the automaton's actions.

    Raises:
        RuntimeError: If the turn does not end within MAX_AUTOMATON_STEPS actions.
    """
    events: list[Event] = []
    for _ in range(MAX_AUTOMATON_STEPS):
        if state.result != BattleResult.ONGOING or state.player_turn != for_player:
            return state, events
        obs = observe(state, for_player=for_player)
        action = bot.choose_action(obs, legal_actions(state))
        state, new_events = apply(state, action)
        if on_action is not None:
            on_action(for_player, obs, action, new_events)
        events += new_events
    raise RuntimeError("automaton turn did not end")
