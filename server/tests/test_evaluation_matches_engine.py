"""Check that row_effects agrees with the engine on real rows."""

from hypothesis import given, settings
from hypothesis import strategies as st

from battle_strategies import Decks, battle_decks, play_randomly
from salon.automata.evaluation import row_effects
from salon.automata.interface import EndTurn
from salon.engine.battle import MAX_HAND, TURN_DRAW, create_battle
from salon.engine.events import CardsDrawn, Damage, ShieldChanged
from salon.engine.observation import observe
from salon.engine.state import DamageSource


@given(st.integers(min_value=0, max_value=2**32 - 1), battle_decks())
@settings(max_examples=50, deadline=None)
def test_row_effects_match_the_engine_on_attack(seed: int, battle: Decks):
    state = create_battle(seed, battle[0], battle[1])
    for before, action, _, events in play_randomly(state, seed, 300):
        if action != EndTurn():
            continue
        side = before.player_turn
        obs = observe(before, side)
        damage, shield, draw = row_effects(obs)

        dealt = [e.amount for e in events
                 if isinstance(e, Damage) and e.source == DamageSource.ATTACK]
        assert dealt == ([damage] if damage > 0 else [])
        if damage >= obs.opponent.shield + obs.opponent.hp:
            continue  # the battle ended before shield and draw

        shields = [
            e.value for e in events if isinstance(e, ShieldChanged) and e.player == side
        ]
        assert shields == ([obs.me.shield + shield] if shield > 0 else [])

        drawn = sum(e.count for e in events if isinstance(e, CardsDrawn))
        room = MAX_HAND - len(obs.hand)
        available = obs.me.deck_count + obs.me.discard_count
        assert drawn == min(TURN_DRAW + draw, room, available)
