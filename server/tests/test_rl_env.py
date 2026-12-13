"""Tests for the Gymnasium environment in salon.rl.env."""

import random
import warnings

import numpy as np
import pytest
from gymnasium.envs.registration import EnvSpec
from gymnasium.utils.env_checker import check_env
from hypothesis import given, settings
from hypothesis import strategies as st

from battle_strategies import Decks, battle_decks, play_randomly
from salon.automata.interface import CardView, EndTurn, Observation, PlayCard, SideView
from salon.automata.registry import AUTOMATA, UnknownAutomatonError
from salon.cards import Color, Tab
from salon.engine.battle import create_battle
from salon.engine.observation import observe
from salon.engine.rules import legal_actions
from salon.engine.state import BattleResult
from salon.rl.env import (
    ATTACK,
    MAX_STEPS,
    N_ACTIONS,
    OBS_SIZE,
    SalonEnv,
    action_index,
    actions_by_index,
    encode_observation,
)

EPISODES = 50
CONNECT_FIRST_SLOT = 1  # always illegal at the start of a turn, when the row is empty

StepRecord = tuple[bytes, bytes, float]


def _card(
    uid: int,
    colors: tuple[Color, ...],
    cost: int = 1,
    damage: int = 0,
    shield: int = 0,
    draw: int = 0,
    tabs: tuple[Tab, ...] = (),
) -> CardView:
    """Build a card view with only the fields that matter in a test."""
    return CardView(uid, f"card_{uid}", f"Card {uid}", colors, cost, damage, shield, draw, tabs)


def _observation(
    hand: tuple[CardView, ...],
    row: tuple[CardView, ...] = (),
    row_tabs: tuple[Tab | None, ...] = (),
) -> Observation:
    """Build an observation with different values on both sides."""
    return Observation(
        me=SideView(hp=30, max_hp=60, shield=3, energy=1, deck_count=6, discard_count=3),
        opponent=SideView(hp=15, max_hp=30, shield=900, energy=3, deck_count=9, discard_count=0),
        hand=hand,
        row=row,
        row_tabs=row_tabs,
        deck_list=(),
        discard=(),
        opponent_hand=((Color.RED,), (Color.RED, Color.BLUE), (Color.PURPLE,)),
        opponent_deck_list=(),
        opponent_discard=(),
        round=5,
    )


def _random_masked_action(env: SalonEnv, rng: random.Random) -> int:
    """Return a random action number allowed by the mask."""
    return int(rng.choice(np.flatnonzero(env.action_masks())))


def _play_episode(
    env: SalonEnv, seed: int | None, agent_seed: int, with_illegal: bool = False
) -> list[StepRecord]:
    """Play one masked random episode and return what the agent saw and got in every step.

    With `with_illegal` an illegal action is tried before every legal one. It is checked
    here and left out of the result.
    """
    rng = random.Random(agent_seed)
    obs, _ = env.reset(seed=seed)
    records = [(obs.tobytes(), env.action_masks().tobytes(), 0.0)]
    done = False
    while not done:
        if with_illegal:
            illegal = int(np.flatnonzero(~env.action_masks())[0])
            same_obs, reward, terminated, truncated, _ = env.step(illegal)
            assert np.array_equal(same_obs, obs)
            assert (reward, terminated, truncated) == (-0.1, False, False)
        obs, reward, terminated, truncated, _ = env.step(_random_masked_action(env, rng))
        records.append((obs.tobytes(), env.action_masks().tobytes(), reward))
        done = terminated or truncated
    return records


@pytest.mark.parametrize("as_player", [True, False])
def test_check_env_passes_without_warnings(as_player: bool) -> None:
    """The Gymnasium checker accepts the environment on both sides."""
    # Without a spec check_env skips some determinism checks and warns about it.
    spec = EnvSpec("Salon-v0", entry_point=SalonEnv, kwargs={"as_player": as_player})
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        check_env(spec.make(disable_env_checker=True).unwrapped)


@pytest.mark.parametrize("as_player", [True, False])
@pytest.mark.parametrize("opponent", sorted(AUTOMATA))
def test_masked_random_agent_always_wins_or_loses(opponent: str, as_player: bool) -> None:
    """Every masked episode ends with +1 or -1 for the agent's side and 0 before that."""
    env = SalonEnv(opponent, as_player=as_player)
    rng = random.Random(0)
    win = BattleResult.WON if as_player else BattleResult.LOST
    for seed in range(EPISODES):
        obs, _ = env.reset(seed=seed)
        terminated = False
        while not terminated:
            assert env._state.player_turn == as_player
            assert env.observation_space.contains(obs)
            legal = actions_by_index(observe(env._state, as_player), legal_actions(env._state))
            assert set(np.flatnonzero(env.action_masks())) == set(legal)
            obs, reward, terminated, truncated, _ = env.step(_random_masked_action(env, rng))
            assert not truncated
            if not terminated:
                assert reward == 0.0
        assert env._state.result != BattleResult.ONGOING
        assert reward == (1.0 if env._state.result == win else -1.0)
        assert not env.action_masks().any()


@pytest.mark.parametrize("as_player", [True, False])
def test_seed_decides_the_episode(as_player: bool) -> None:
    """The same seed repeats a series of episodes, another seed or opponent changes it."""
    first = SalonEnv(as_player=as_player)
    second = SalonEnv(as_player=as_player)
    opening = _play_episode(first, seed=7, agent_seed=1)
    following = _play_episode(first, seed=None, agent_seed=1)

    assert _play_episode(second, seed=7, agent_seed=1) == opening
    assert _play_episode(second, seed=None, agent_seed=1) == following
    assert following[0] != opening[0]  # the deal itself is new, not only the opponent's moves
    assert _play_episode(second, seed=8, agent_seed=1) != opening

    cog = SalonEnv("cog", as_player=as_player)
    custodian = SalonEnv("custodian", as_player=as_player)
    assert _play_episode(cog, seed=7, agent_seed=1) == opening
    assert _play_episode(custodian, seed=7, agent_seed=1) != opening


def test_vector_describes_the_observation() -> None:
    """Every part of the observation lands in its place, scaled and clipped to 1."""
    hand = (
        _card(1, (Color.RED, Color.BLUE), cost=2, damage=5, draw=1,
              tabs=(Tab(Color.BLUE, 2), Tab(Color.RED, 0))),
        _card(2, (Color.GREEN,), cost=0, shield=4),
    )
    row = (
        _card(3, (Color.RED,), damage=5, draw=1, tabs=(Tab(Color.GREEN, 2),)),
        _card(4, (Color.GREEN,), shield=4, tabs=(Tab(Color.BLUE, 1), Tab(Color.RED, 0))),
    )
    vector = encode_observation(_observation(hand, row, (None, Tab(Color.GREEN, 2))))

    me = [30 / 60, 1.0, 3 / 30, 1 / 3, 6 / 30, 3 / 30]
    opponent = [15 / 60, 30 / 60, 1.0, 1.0, 9 / 30, 0.0]
    first_card = [1, 0, 1, 0, 1.0, 5 / 10, 0.0, 1 / 3, 1 / 6, 0.0, 3 / 6, 0.0]
    second_card = [0, 1, 0, 0, 0.0, 0.0, 4 / 10, 0.0, 0.0, 0.0, 0.0, 0.0]
    empty_slots = [0.0] * (5 * 12)
    last_tabs = [0, 0, 1, 0, 1 / 5, 1, 0, 0, 0, 0.0]
    row_totals = [5 / 30, 6 / 30, 1 / 10]
    card_backs = [2 / 7, 0.0, 1 / 7, 1 / 7]
    expected = (
        me + opponent + [5 / 20] + first_card + second_card + empty_slots
        + last_tabs + row_totals + card_backs
    )
    assert vector.dtype == np.float32
    assert vector.shape == (OBS_SIZE,) == (114,)
    assert vector.tolist() == pytest.approx(expected)


@given(st.integers(min_value=0, max_value=2**32 - 1), battle_decks())
@settings(max_examples=50, deadline=None)
def test_every_legal_action_has_its_own_index(seed: int, battle: Decks) -> None:
    """Legal actions of random battles get different numbers in range, the attack gets 21."""
    state = create_battle(seed, battle[0], battle[1])
    for before, _, _, _ in play_randomly(state, seed, 60):
        obs = observe(before, before.player_turn)
        legal = legal_actions(before)
        by_index = actions_by_index(obs, legal)
        assert len(by_index) == len(legal)
        assert set(by_index.values()) == set(legal)
        assert set(by_index) <= set(range(N_ACTIONS))
        assert by_index[ATTACK] == EndTurn()


def test_connect_index_points_at_the_activated_tab() -> None:
    """The number says which tab of the last card is used, or that a new chain starts."""
    last = _card(9, (Color.RED,), tabs=(Tab(Color.GREEN, 1), Tab(Color.BLUE, 1)))
    hand = (
        _card(1, (Color.GREEN,)),
        _card(2, (Color.BLUE,)),
        _card(3, (Color.BLUE, Color.GREEN)),
    )
    obs = _observation(hand, (last,), (None,))

    assert action_index(obs, PlayCard(1, connect=False)) == 0
    assert action_index(obs, PlayCard(1)) == 1
    assert action_index(obs, PlayCard(2)) == 5
    assert action_index(obs, PlayCard(3, connect=False)) == 6
    assert action_index(obs, PlayCard(3, tab_color=Color.GREEN)) == 7
    assert action_index(obs, PlayCard(3, tab_color=Color.BLUE)) == 8


def test_illegal_action_changes_nothing_and_costs_a_penalty() -> None:
    """An episode with illegal tries in between goes the same way as one without them."""
    env = SalonEnv()
    plain = _play_episode(env, seed=3, agent_seed=2)
    assert _play_episode(env, seed=3, agent_seed=2, with_illegal=True) == plain
    assert _play_episode(SalonEnv(as_player=True), seed=3, agent_seed=2) == plain


def test_wrong_use_is_rejected() -> None:
    """Unknown opponents, unknown numbers and steps outside an episode raise errors."""
    with pytest.raises(UnknownAutomatonError):
        SalonEnv("nobody")

    env = SalonEnv()
    with pytest.raises(RuntimeError):
        env.step(ATTACK)

    env.reset(seed=0)
    for number in (-1, N_ACTIONS):
        with pytest.raises(ValueError):
            env.step(number)

    _play_episode(env, seed=0, agent_seed=0)
    with pytest.raises(RuntimeError):
        env.step(ATTACK)


def test_max_steps_truncates_the_episode() -> None:
    """An agent that only tries illegal actions is stopped after MAX_STEPS steps."""
    env = SalonEnv()
    env.reset(seed=0)
    for _ in range(MAX_STEPS - 1):
        _, _, terminated, truncated, _ = env.step(CONNECT_FIRST_SLOT)
        assert not terminated and not truncated
    _, _, terminated, truncated, _ = env.step(CONNECT_FIRST_SLOT)
    assert truncated and not terminated
