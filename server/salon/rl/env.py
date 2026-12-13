"""Gymnasium environment in which an RL agent plays battles against a registered automaton.

The agent sees only its own `Observation`, encoded as a vector of numbers, and picks an
action number. `SalonEnv.action_masks` tells which numbers are legal, under the method name
that MaskablePPO calls. The game rules stay in the engine.
"""

from __future__ import annotations

from typing import Any

import gymnasium
import numpy as np
from gymnasium import spaces

from salon.automata.evaluation import play_tab, row_effects
from salon.automata.interface import Action, CardView, EndTurn, Observation, SideView
from salon.automata.registry import create_automaton
from salon.cards import Color, Tab, load_deck
from salon.engine.apply import apply
from salon.engine.battle import MAX_HAND, create_battle
from salon.engine.observation import observe
from salon.engine.rules import legal_actions
from salon.engine.state import BattleResult
from salon.engine.turn import automaton_turn


DECK_ID = "starter"
START_HP = 30
N_ACTIONS = 22
ATTACK = 21
ACTIONS_PER_SLOT = 3  # new chain, connect to tab 1, connect to tab 2
MAX_STEPS = 1000  # only a safeguard, sudden death ends every battle much earlier
MAX_SEED = 2**31 - 1
WIN_REWARD = 1.0
LOSS_REWARD = -1.0
ILLEGAL_PENALTY = -0.1
CARD_COLORS = (Color.RED, Color.GREEN, Color.BLUE, Color.PURPLE)
TAB_COLORS = (Color.RED, Color.GREEN, Color.BLUE, Color.RAINBOW)
OBS_SIZE = 114
CARD_SIZE = 12
TAB_SIZE = 5
LAST_CARD_TABS = 2

# Values that become 1.0 in the vector, anything above them is clipped.
HP_SCALE = 60
SHIELD_SCALE = 30
ENERGY_SCALE = 3
PILE_SCALE = 30
ROUND_SCALE = 20
COST_SCALE = 2
CARD_EFFECT_SCALE = 10
CARD_DRAW_SCALE = 3
TAB_SCALE = 5
ROW_EFFECT_SCALE = 30
ROW_DRAW_SCALE = 10


def _scale(value: int, maximum: int) -> float:
    """Return `value` as a part of `maximum`, at most 1."""
    return min(value / maximum, 1.0)


def _encode_side(side: SideView) -> list[float]:
    """Return the 6 numbers of one side."""
    return [
        _scale(side.hp, HP_SCALE),
        _scale(side.max_hp, HP_SCALE),
        _scale(side.shield, SHIELD_SCALE),
        _scale(side.energy, ENERGY_SCALE),
        _scale(side.deck_count, PILE_SCALE),
        _scale(side.discard_count, PILE_SCALE),
    ]


def _encode_colors(colors: tuple[Color, ...]) -> list[float]:
    """Return one number per card color: 1 when the card has it, otherwise 0."""
    return [float(color in colors) for color in CARD_COLORS]


def _encode_card(card: CardView) -> list[float]:
    """Return the 12 numbers of a card in hand: colors, cost, effects and tabs by color."""
    tabs = [0.0] * len(TAB_COLORS)
    for tab in card.tabs:
        # A +0 tab still connects cards, so it must differ from no tab.
        tabs[TAB_COLORS.index(tab.color)] = _scale(tab.value + 1, TAB_SCALE + 1)
    effects = [
        _scale(card.cost, COST_SCALE),
        _scale(card.damage, CARD_EFFECT_SCALE),
        _scale(card.shield, CARD_EFFECT_SCALE),
        _scale(card.draw, CARD_DRAW_SCALE),
    ]
    return _encode_colors(card.colors) + effects + tabs


def _encode_tab(tab: Tab) -> list[float]:
    """Return the 5 numbers of a tab of the last row card: its color and its value."""
    numbers = [0.0] * len(TAB_COLORS)
    numbers[TAB_COLORS.index(tab.color)] = 1.0
    return numbers + [_scale(tab.value, TAB_SCALE)]


def _encode_hand(hand: tuple[CardView, ...]) -> list[float]:
    """Return the numbers of all hand slots, zeros for the empty ones."""
    numbers = []
    for card in hand:
        numbers += _encode_card(card)
    empty_slots = MAX_HAND - len(hand)
    return numbers + [0.0] * (empty_slots * CARD_SIZE)


def _encode_last_tabs(row: tuple[CardView, ...]) -> list[float]:
    """Return the numbers of the tabs the next card can connect to, in the card's order."""
    tabs = row[-1].tabs if row else ()
    numbers = []
    for tab in tabs:
        numbers += _encode_tab(tab)
    missing_tabs = LAST_CARD_TABS - len(tabs)
    return numbers + [0.0] * (missing_tabs * TAB_SIZE)


def _encode_card_backs(opponent_hand: tuple[tuple[Color, ...], ...]) -> list[float]:
    """Return for every color how many cards in the opponent's hand have it."""
    numbers = []
    for color in CARD_COLORS:
        count = sum(color in colors for colors in opponent_hand)
        numbers.append(_scale(count, MAX_HAND))
    return numbers


def encode_observation(obs: Observation) -> np.ndarray:
    """Return the observation as OBS_SIZE numbers from 0 to 1.

    The order is: own side, opponent's side, round, hand slots, tabs of the last row card,
    row totals (damage, shield, draw without the base turn draw), opponent's card backs.
    """
    damage, shield, draw = row_effects(obs)
    numbers = _encode_side(obs.me) + _encode_side(obs.opponent)
    numbers.append(_scale(obs.round, ROUND_SCALE))
    numbers += _encode_hand(obs.hand)
    numbers += _encode_last_tabs(obs.row)
    numbers.append(_scale(damage, ROW_EFFECT_SCALE))
    numbers.append(_scale(shield, ROW_EFFECT_SCALE))
    numbers.append(_scale(draw, ROW_DRAW_SCALE))
    numbers += _encode_card_backs(obs.opponent_hand)
    return np.array(numbers, dtype=np.float32)


def _hand_slot(obs: Observation, uid: int) -> int:
    """Return the position in hand of the card with this uid."""
    for slot, card in enumerate(obs.hand):
        if card.uid == uid:
            return slot
    raise ValueError(f"card {uid} is not in hand")


def action_index(obs: Observation, action: Action) -> int:
    """Return the number of a legal action.

    Every hand slot has three numbers in a row: new chain, connect to the first tab and
    connect to the second tab of the last row card. The last number is the attack.
    """
    if isinstance(action, EndTurn):
        return ATTACK
    first_index = _hand_slot(obs, action.card_uid) * ACTIONS_PER_SLOT
    tab = play_tab(obs, action)
    if tab is None:
        return first_index
    return first_index + 1 + obs.row[-1].tabs.index(tab)


def actions_by_index(obs: Observation, legal: list[Action]) -> dict[int, Action]:
    """Return the legal actions under their numbers."""
    return {action_index(obs, action): action for action in legal}


class SalonEnv(gymnasium.Env):
    """One battle per episode, played by the agent against an automaton from the registry.

    A step is one action of the agent. After its attack the opponent plays a whole turn, so
    the agent always sees its own turn or the end of the battle. The reward is WIN_REWARD or
    LOSS_REWARD at the end of the battle and 0 before. An illegal action changes nothing and
    costs ILLEGAL_PENALTY.
    """

    def __init__(self, opponent: str = "cog", as_player: bool = True) -> None:
        """Set up the spaces and the opponent.

        Args:
            opponent: Name of the opponent in the automaton registry.
            as_player: True when the agent plays the player side, which starts the battle.
                False when it plays the enemy side.

        Raises:
            UnknownAutomatonError: If the opponent is not in the registry.
        """
        self.observation_space = spaces.Box(0.0, 1.0, (OBS_SIZE,), np.float32)
        self.action_space = spaces.Discrete(N_ACTIONS)
        self.opponent = opponent
        self.as_player = as_player
        self._bot = create_automaton(opponent, seed=0)  # fail now, not in the first reset
        self._deck = load_deck(DECK_ID)
        self._state = None
        self._legal: dict[int, Action] = {}
        self._steps = 0
        self._running = False

    def reset(
        self, *, seed: int | None = None, options: dict[str, Any] | None = None
    ) -> tuple[np.ndarray, dict[str, Any]]:
        """Start a new battle and return the agent's first observation.

        The battle and the opponent get their seeds from the environment's generator, so one
        seed fixes this episode and the ones after it.
        """
        super().reset(seed=seed)
        # random.Random does not accept numpy integers.
        battle_seed = int(self.np_random.integers(MAX_SEED))
        opponent_seed = int(self.np_random.integers(MAX_SEED))
        self._bot = create_automaton(self.opponent, opponent_seed)
        self._state = create_battle(
            battle_seed, self._deck, self._deck, player_hp=START_HP, enemy_hp=START_HP
        )
        self._steps = 0
        self._running = True
        self._let_opponent_play()
        return self._observe(), {}

    def step(self, action: int) -> tuple[np.ndarray, float, bool, bool, dict[str, Any]]:
        """Play the action with this number and return what Gymnasium expects from a step.

        Raises:
            RuntimeError: If no episode is running.
            ValueError: If the number is outside the action space.
        """
        if not self._running:
            raise RuntimeError("no episode is running, call reset() first")
        if not self.action_space.contains(action):
            raise ValueError(f"action must be 0-{N_ACTIONS - 1}, got {action!r}")

        self._steps += 1
        reward = ILLEGAL_PENALTY
        legal_action = self._legal.get(int(action))
        if legal_action is not None:
            self._state, _ = apply(self._state, legal_action)
            self._let_opponent_play()
            reward = self._result_reward()

        terminated = self._state.result != BattleResult.ONGOING
        truncated = not terminated and self._steps >= MAX_STEPS
        self._running = not (terminated or truncated)
        return self._observe(), reward, terminated, truncated, {}

    def action_masks(self) -> np.ndarray:
        """Return for every action number whether it is legal now."""
        mask = np.zeros(N_ACTIONS, dtype=bool)
        mask[list(self._legal)] = True
        return mask

    def _let_opponent_play(self) -> None:
        """Play the opponent's turn, or do nothing when it is the agent's turn."""
        self._state, _ = automaton_turn(self._state, self._bot, for_player=not self.as_player)

    def _observe(self) -> np.ndarray:
        """Return the agent's encoded observation and remember its legal actions."""
        obs = observe(self._state, for_player=self.as_player)
        self._legal = actions_by_index(obs, legal_actions(self._state))
        return encode_observation(obs)

    def _result_reward(self) -> float:
        """Return the reward for the current battle result, seen from the agent's side."""
        if self._state.result == BattleResult.ONGOING:
            return 0.0
        player_won = self._state.result == BattleResult.WON
        if player_won == self.as_player:
            return WIN_REWARD
        return LOSS_REWARD
