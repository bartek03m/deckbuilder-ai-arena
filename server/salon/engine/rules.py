from salon.automata.interface import Action, EndTurn, PlayCard
from salon.engine.state import BattleResult, BattleState, RowCard, GameCard
from salon.cards import Tab, Color
from salon.engine.battle import TURN_DRAW


def matching_tabs(previous: RowCard, card: GameCard) -> list[Tab]:
    colors = card.instance.card.colors                          # card can have multiple colors
    return [tab for tab in previous.card.instance.tabs if tab.color in colors]


def legal_actions(state: BattleState) ->list[Action]:
    if state.result != BattleResult.ONGOING:
        return []
    side = state.active_side
    actions = [] # type -> list[Action]
    previous = state.row[-1] if state.row else None
    for card in side.hand:
        cost = card.instance.card.cost
        if side.energy >= cost:
            actions.append(PlayCard(card_uid=card.uid, connect = False)) 
        
        # those two ifs make sense together because even if a tab and card match player always can start new combination for card's full price

        if previous is not None and max(0, cost-1) <= side.energy:
            tabs = matching_tabs(previous=previous, card=card)
            if len(tabs) == 1:
                actions.append(PlayCard(card_uid=card.uid, connect = True))
            else:
                for tab in tabs:
                    actions.append(PlayCard(card_uid=card.uid, connect = True, tab_color=tab.color))
    actions.append(EndTurn())
    return actions


def play_preview(state: BattleState, action: PlayCard) ->tuple[int, Tab | None]: # int -> cost
    card = next((c for c in state.active_side.hand if c.uid==action.card_uid), None)
    
    if card is None:
        raise ValueError(f"card {action.card_uid} is not in hand")

    cost = card.instance.card.cost
    
    if not action.connect:
        return cost, None
    else:
        previous_card = state.row[-1]
        tabs = matching_tabs(previous_card, card)
        if action.tab_color is None: # there is only one tab that can be connected
            tab = tabs[0]
        else:
            tab = next(t for t in tabs if t.color == action.tab_color)
        return max(0,cost - 1), tab


def attack_totals(row: list[RowCard]) -> tuple[int, int, int]: #damage, shield, draw
    damage = shield = 0
    draw = TURN_DRAW

    for row_card in row:
        effects = row_card.card.instance.card
        shield += effects.shield
        damage += effects.damage
        draw += effects.draw

        tab = row_card.tab
        if tab is not None:
            if tab.color == Color.RED:
                damage += tab.value
            if tab.color == Color.GREEN:
                shield += tab.value
            if tab.color == Color.BLUE:
                draw += tab.value
    return damage, shield, draw


def can_undo(state: BattleState) -> bool:
    """True when the last card in the row can be taken back: the row is not empty and the battle goes on."""
    if state.result == BattleResult.ONGOING:
        return bool(state.row)
    return False
