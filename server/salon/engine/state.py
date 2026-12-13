"""Battle state: the cards in play, both sides, the row and the result of one battle."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from enum import Enum

from salon.cards import CardInstance, Tab


class BattleResult(str, Enum):
    """Result of the battle for the player side: still going, won or lost."""

    ONGOING = "ongoing"
    WON = "won"
    LOST = "lost"


class DamageSource(str, Enum):
    """What dealt the damage: an attack or the sudden death loss at the start of a turn."""

    ATTACK = "attack"
    SUDDEN_DEATH = "sudden_death"


@dataclass(frozen=True)  # frozen means not changeable after creation
class GameCard:
    """Concrete card in a battle."""

    uid: int  # type here is only a suggestion / is not enforced
    instance: CardInstance


@dataclass
class SideState:
    """Everything that belongs to one side (player or enemy)."""

    hp: int
    max_hp: int
    shield: int = 0
    energy: int = 0
    deck: list[GameCard] = field(default_factory=list)  # top of the deck = end of the list
    hand: list[GameCard] = field(default_factory=list)  # field(...) creates those lists by default
    discard: list[GameCard] = field(default_factory=list)

    @property
    def deck_count(self) -> int:
        """Number of cards in the deck."""
        return len(self.deck)

    @property
    def discard_count(self) -> int:
        """Number of cards in the discard pile."""
        return len(self.discard)

    def clone_side(self) -> SideState:
        """Return a copy with new deck, hand and discard lists; the frozen cards are shared.

        Copy every new field of SideState here, or the copy silently gets its default value.
        Also give it a non-default value in `sample_state` of tests/test_clone_state.py, so
        the tests there can tell whether the copy keeps it.
        """
        return SideState(
            hp=self.hp,
            max_hp=self.max_hp,
            shield=self.shield,
            energy=self.energy,
            deck=list(self.deck),
            hand=list(self.hand),
            discard=list(self.discard),
        )


@dataclass(frozen=True)
class RowCard:
    """A card in the row; frozen, so copies of the battle state share the same entries."""

    card: GameCard
    paid: int
    hand_index: int
    connected: bool = False  # by default card is not connected
    tab: Tab | None = None  # tab is Tab if there is connection or is None (by default is None)


@dataclass
class BattleState:
    """Whole state of one battle: both sides, the row, the round, the rng and the result."""

    player: SideState
    enemy: SideState
    row: list[RowCard]
    round: int
    rng: random.Random      # the ONLY source of randomness in a battle
    player_turn: bool = True    # True -> player's turn , False = bot
    result: BattleResult = BattleResult.ONGOING  # game starts as ongoing

    # two properties to check whose turn is it
    @property
    def active_side(self) -> SideState:
        """Side whose turn it is."""
        return self.player if self.player_turn else self.enemy

    @property
    def inactive_side(self) -> SideState:
        """Side waiting for its turn."""
        return self.enemy if self.player_turn else self.player

    def clone_state(self) -> BattleState:
        """Return an independent copy of the battle, fast enough to make on every apply.

        Zone and row lists are new, while the frozen cards and row entries are shared.
        Copy every new field of BattleState here, or the copy silently gets its default value.
        Also give it a non-default value in `sample_state` of tests/test_clone_state.py, so
        the tests there can tell whether the copy keeps it.
        """
        return BattleState(
            player=self.player.clone_side(),
            enemy=self.enemy.clone_side(),
            row=list(self.row),
            round=self.round,
            rng=_copy_rng(self.rng),
            player_turn=self.player_turn,
            result=self.result,
        )


def _copy_rng(rng: random.Random) -> random.Random:
    """Return a new generator in the same state as `rng`, so both draw the same numbers."""
    # __new__ skips seeding, which setstate overwrites anyway; this makes the copy much faster.
    clone = random.Random.__new__(random.Random)
    clone.setstate(rng.getstate())
    return clone
