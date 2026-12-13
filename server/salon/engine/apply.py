from salon.automata.interface import Action, PlayCard
from salon.engine.events import (CardPlayed, CardsDiscarded, EnergyChanged, Event,
                                 TabActivated, Damage, BattleEnded, ShieldChanged,
                                 CardsDrawn, TurnStarted, CardReturned)
from salon.engine.rules import legal_actions, play_preview, attack_totals, can_undo
from salon.engine.state import BattleState, RowCard, BattleResult, DamageSource
from salon.engine.battle import TURN_ENERGY, draw_cards, sudden_death_loss


def apply(state: BattleState, action: Action) -> tuple[BattleState, list[Event]]:
    
    if action not in legal_actions(state):
        raise ValueError(f"illegal action: {action}")
    
    clone_state = state.clone_state() # we work on a copy, so `state` stays untouched
    events = [] #type list[Event]

    if isinstance(action, PlayCard):
        _play_card(clone_state, action, events)
    else:
        _end_turn(clone_state, events)
    return clone_state, events

def _play_card(state: BattleState, action: PlayCard, events: list[Event]) -> None:
    player = state.player_turn
    side = state.active_side
    card = next(c for c in side.hand if c.uid == action.card_uid) # next stops at the first fitting element
    hand_index = side.hand.index(card)
    previous = state.row[-1] if state.row else None
    cost, tab = play_preview(state, action)

    side.hand.remove(card)
    side.energy -= cost
    state.row.append(RowCard(card, connected=action.connect, tab=tab, paid=cost, hand_index=hand_index))

    events.append(CardPlayed(by_player=player, card=card))
    if tab is not None:
        events.append(TabActivated(card_uid=previous.card.uid, tab=tab))
    events.append(EnergyChanged(player=player, value=side.energy))

def _end_turn(state: BattleState, events: list[Event]) -> None:
    player = state.player_turn
    side = state.active_side
    enemy = state.inactive_side

    damage, shield, draw = attack_totals(state.row)

    if damage > 0:
        absorbed = min(enemy.shield, damage)
        enemy.shield -= absorbed
        enemy.hp = max(0, enemy.hp - (damage - absorbed))
        events.append(Damage(to_player=not player, amount=damage, absorbed=absorbed, hp=enemy.hp, shield=enemy.shield))
        if enemy.hp == 0:
            state.result = BattleResult.WON if player else BattleResult.LOST
            events.append(BattleEnded(state.result))
            return

    if shield > 0:
        side.shield += shield
        events.append(ShieldChanged(player=player, value=side.shield))

    drawn = draw_cards(state, side, draw)
    if drawn:
        events.append(CardsDrawn(player=player, count=len(drawn), cards=tuple(drawn)))

    discarded = tuple(entry.card.uid for entry in state.row)
    side.discard.extend(entry.card for entry in state.row)
    state.row = []
    if discarded:
        events.append(CardsDiscarded(player=player, card_uids=discarded))

    state.player_turn = not player  # side switch
    if state.player_turn:
        state.round += 1

    _start_turn(state, events)


def _start_turn(state: BattleState, events: list[Event]) -> None:
    """Start the active side's turn: TurnStarted, shield reset, sudden death loss, then energy."""
    events.append(TurnStarted(player=state.player_turn, round=state.round))
    new_side = state.active_side

    if new_side.shield > 0:
        new_side.shield = 0
        events.append(ShieldChanged(player=state.player_turn, value=0))

    loss = sudden_death_loss(state.round)
    if loss > 0:
        new_side.hp = max(0, new_side.hp - loss)
        events.append(Damage(to_player=state.player_turn, amount=loss, absorbed=0, hp=new_side.hp,
                             shield=new_side.shield, source=DamageSource.SUDDEN_DEATH))

    if new_side.hp == 0:
        state.result = BattleResult.LOST if state.player_turn else BattleResult.WON
        events.append(BattleEnded(state.result))
        return

    new_side.energy = TURN_ENERGY
    events.append(EnergyChanged(player=state.player_turn, value=TURN_ENERGY))


def undo_last_card(state: BattleState) -> tuple[BattleState, list[Event]]:
    """Take the last card from the row back to its place in the hand and refund what it cost.

    Pure function like apply: the given state is not changed
    """
    if not can_undo(state):
        raise ValueError("nothing to undo")

    new = state.clone_state()
    side = new.active_side
    events = []

    undo_card = new.row.pop(-1)
    side.hand.insert(undo_card.hand_index, undo_card.card)
    side.energy += undo_card.paid
    events.append(CardReturned(player=new.player_turn, card=undo_card.card,
                               hand_index=undo_card.hand_index, energy=side.energy))
    return new, events
