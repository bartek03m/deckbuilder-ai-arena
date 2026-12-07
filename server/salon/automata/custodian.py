"""Custodian - a greedy automaton.

Scores every legal play with an evaluation function and plays the best one.
"""

import math
import random

from salon.automata.evaluation import play_cost, play_effects, row_effects, useful_draw
from salon.automata.interface import Action, EndTurn, Observation, PlayCard
from salon.cards import Color


DAMAGE_WEIGHT = 1.0
SHIELD_WEIGHT = 1.5
EXCESS_SHIELD_WEIGHT = 0.1
DRAW_WEIGHT = 2.0
COST_WEIGHT = 1.0
CHAIN_BONUS = 3.0
ABSORBED_WEIGHT = 0.2
KILL_BONUS = 100.0


def _threat(obs: Observation) -> int:
    """Return the damage the opponent is expected to deal next turn."""
    count = 0

    for back in obs.opponent_hand:
        if Color.RED in back or Color.PURPLE in back:
            count += 1
    return 5 * min(3, count)


def _row_value(obs: Observation, damage: int, shield: int, draw: int) -> float:
    """Return how much a row with these effect totals is worth."""
    # how much damage will go through enemy shield
    through = max(0, damage - obs.opponent.shield)
    absorbed = damage - through  # how much enemy shield will absorb
    value = through * DAMAGE_WEIGHT + absorbed * ABSORBED_WEIGHT

    if through >= obs.opponent.hp:
        value += KILL_BONUS  # a lethal row beats anything else

    useful = min(shield, _threat(obs))  # shield that blocks the expected attack
    excess = shield - useful  # shield above the expected attack is almost worthless
    value += useful * SHIELD_WEIGHT + excess * EXCESS_SHIELD_WEIGHT

    value += draw * DRAW_WEIGHT
    return value


def _leave_chain(obs: Observation, action: PlayCard) -> bool:
    """Return True if another card in hand matches a tab of the played card."""
    card = next(c for c in obs.hand if c.uid == action.card_uid)
    others = [c for c in obs.hand if c.uid != action.card_uid]

    for tab in card.tabs:
        for other in others:
            if tab.color in other.colors:
                return True
    return False


def _score(obs: Observation, action: PlayCard) -> float:
    """Return how much playing this card improves the row, minus its cost."""
    row_damage, row_shield, row_draw = row_effects(obs)
    damage, shield, draw = play_effects(obs, action)

    hand_size = len(obs.hand) - 1  # -1 because the played card leaves the hand
    before = _row_value(obs, row_damage, row_shield, useful_draw(hand_size, row_draw))
    after = _row_value(obs, row_damage + damage, row_shield + shield,
                       useful_draw(hand_size, row_draw + draw))
    score = after - before - play_cost(obs, action) * COST_WEIGHT
    if _leave_chain(obs, action):
        score += CHAIN_BONUS
    return score


class Custodian:
    """Greedy automaton that plays the best scored card."""

    name = "Custodian"

    def __init__(self, seed: int = 0):
        """Create the automaton with its own random generator for tie breaks."""
        self.rng = random.Random(seed)

    def choose_action(self, obs: Observation, legal: list[Action]) -> Action:
        """Play the best scoring card, or end the turn if no play scores above 0."""
        plays = [a for a in legal if isinstance(a, PlayCard)]
        if not plays:
            return EndTurn()
        scores = [_score(obs, a) for a in plays]
        best = max(scores)
        if best <= 0:
            return EndTurn()

        best_plays = [a for a, s in zip(plays, scores) if math.isclose(s, best)]
        return self.rng.choice(best_plays)
