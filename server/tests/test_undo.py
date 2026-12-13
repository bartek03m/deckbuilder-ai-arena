"""Taking back the last card from the row before "Attack!"."""

import random

import grpc
import pytest
from hypothesis import given, settings, strategies as st

from salon_proto import game_pb2 as pb
from salon_proto import game_pb2_grpc as rpc

from salon.automata.interface import PlayCard
from salon.cards import CardDef, CardInstance, Color, Tab, load_deck
from salon.engine.apply import apply, undo_last_card
from salon.engine.battle import create_battle
from salon.engine.events import CardReturned
from salon.engine.rules import can_undo, legal_actions
from salon.engine.state import BattleResult, GameCard
from salon.grpc_server import convert
from salon.grpc_server.main import create_server
from salon.grpc_server.servicer import Game

STRIKE = CardDef("strike", "Strike", (Color.RED,), 1, 5, 0, 0, "starter")
BLOCK = CardDef("block", "Block", (Color.GREEN,), 1, 0, 4, 0, "starter")


def _battle(seed=1):
    deck = load_deck("starter")
    return create_battle(seed, deck, deck)


def _snapshot(state):
    """Everything undo must restore: cards and their order, energy and the rng."""
    side = state.active_side
    return ([c.uid for c in side.hand], [c.uid for c in side.deck], [c.uid for c in side.discard],
            [e.card.uid for e in state.row], side.energy, state.rng.getstate())


# engine

@given(st.integers(min_value=0, max_value=10_000), st.integers(min_value=1, max_value=5))
@settings(max_examples=50, deadline=None)
def test_playing_cards_and_undoing_all_gives_the_same_state(seed, plays):
    state = _battle(seed)
    state.player.energy = 5
    before = _snapshot(state)
    rng = random.Random(seed)

    played = 0
    for _ in range(plays):
        options = [a for a in legal_actions(state) if isinstance(a, PlayCard)]
        if not options:
            break
        state, _ = apply(state, rng.choice(options))
        played += 1

    for _ in range(played):
        state, events = undo_last_card(state)
        assert len(events) == 1 and isinstance(events[0], CardReturned)

    assert _snapshot(state) == before
    assert not can_undo(state)


def test_connected_card_returns_only_what_it_cost():
    strike = GameCard(100, CardInstance(STRIKE, (Tab(Color.GREEN, 2),)))
    block = GameCard(101, CardInstance(BLOCK, ()))
    state = _battle()
    state.player.hand = [strike, block]
    state.player.energy = 3
    state, _ = apply(state, PlayCard(card_uid=strike.uid, connect=False))   # cost 1
    state, _ = apply(state, PlayCard(card_uid=block.uid, connect=True))     # cost 1 - 1 = 0
    assert state.player.energy == 2

    state, events = undo_last_card(state)
    assert state.player.energy == 2                                         # nothing to give back
    assert events == [CardReturned(player=True, card=block, hand_index=0, energy=2)]

    state, events = undo_last_card(state)
    assert state.player.energy == 3
    assert events == [CardReturned(player=True, card=strike, hand_index=0, energy=3)]


def test_cannot_undo_with_an_empty_row():
    state = _battle()
    assert not can_undo(state)
    with pytest.raises(ValueError):
        undo_last_card(state)


def test_cannot_undo_after_the_battle_ended():
    state = _battle()
    state, _ = apply(state, legal_actions(state)[0])
    state.result = BattleResult.WON
    assert not can_undo(state)
    with pytest.raises(ValueError):
        undo_last_card(state)


def test_undo_does_not_change_the_given_state():
    state = _battle()
    state, _ = apply(state, legal_actions(state)[0])
    before = _snapshot(state)
    undo_last_card(state)
    assert _snapshot(state) == before


def test_can_undo_is_sent_only_on_the_players_turn():
    state = _battle()
    assert convert.state_to_proto(state).can_undo is False
    state, _ = apply(state, legal_actions(state)[0])
    assert convert.state_to_proto(state).can_undo is True
    state.player_turn = False                                   # the automaton never undoes
    assert convert.state_to_proto(state).can_undo is False


# gRPC

@pytest.fixture
def stub():
    server, port = create_server("127.0.0.1:0", Game())
    server.start()
    channel = grpc.insecure_channel(f"127.0.0.1:{port}")
    yield rpc.GameStub(channel)
    channel.close()
    server.stop(0)


def test_undo_card_returns_card_and_energy(stub):
    run = stub.StartRun(pb.StartRunRequest(seed=1))
    card = run.battle.hand[0]
    played = stub.PlayCard(pb.PlayCardRequest(session_id=run.session_id, card_uid=card.uid))
    assert played.state.can_undo

    result = stub.UndoCard(pb.UndoCardRequest(session_id=run.session_id))
    assert [e.WhichOneof("kind") for e in result.events] == ["card_returned"]
    returned = result.events[0].card_returned
    assert returned.card.uid == card.uid
    assert returned.hand_index == 0
    assert returned.energy == run.battle.player.energy
    assert [c.uid for c in result.state.hand] == [c.uid for c in run.battle.hand]
    assert result.state.player.energy == run.battle.player.energy
    assert len(result.state.row) == 0
    assert not result.state.can_undo


def test_undo_card_with_an_empty_row_is_rejected(stub):
    run = stub.StartRun(pb.StartRunRequest(seed=1))
    with pytest.raises(grpc.RpcError) as err:
        stub.UndoCard(pb.UndoCardRequest(session_id=run.session_id))
    assert err.value.code() == grpc.StatusCode.FAILED_PRECONDITION