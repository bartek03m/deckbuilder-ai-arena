using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading.Tasks;
using Grpc.Core;
using Salon.Proto;
using ProtoCard = Salon.Proto.Card;
using ProtoColor = Salon.Proto.Color;

// Fake server for working on the client without Python.
// Returns sample data and every kind of event so the UI can be built before the engine exists.
// These are NOT game rules (those live only in the Python engine), just a fixed script.
public sealed class MockGameService : IGameService
{
	private const string MockSessionId = "mock-session";
	private const int PlayerMaxHp = 50;
	private const int EnemyMaxHp = 30;
	private const int TurnEnergy = 3;
	private const int TurnDraw = 3;
	private const int StartHand = 5;
	private const int MaxHand = 7;
	private const int EnemyStrikeDamage = 3;

	private sealed record RowEntry(ProtoCard Card, int Paid, int HandIndex, Tab ActivatedTab);

	private static readonly ProtoCard[] PlayerSamples =
	{
		new ProtoCard
		{
			DefId = "strike", Name = "Strike", Colors = { ProtoColor.Red }, Cost = 1, Damage = 5,
			Tabs = { new Tab { Color = ProtoColor.Green, Value = 2 } },
		},
		new ProtoCard
		{
			DefId = "block", Name = "Block", Colors = { ProtoColor.Green }, Cost = 1, Shield = 4,
			Tabs = { new Tab { Color = ProtoColor.Red, Value = 2 } },
		},
		new ProtoCard
		{
			DefId = "ponder", Name = "Ponder", Colors = { ProtoColor.Blue }, Cost = 1, Draw = 2,
			Tabs = { new Tab { Color = ProtoColor.Red, Value = 1 } },
		},
		new ProtoCard { DefId = "strike", Name = "Strike", Colors = { ProtoColor.Red }, Cost = 1, Damage = 5 },
		new ProtoCard { DefId = "block", Name = "Block", Colors = { ProtoColor.Green }, Cost = 1, Shield = 4 },
	};

	private static readonly ProtoColor[][] EnemyBackSamples =
	{
		new[] { ProtoColor.Red },
		new[] { ProtoColor.Green },
		new[] { ProtoColor.Red },
		new[] { ProtoColor.Blue },
		new[] { ProtoColor.Red, ProtoColor.Blue },
	};

	private readonly List<ProtoCard> _hand = new();
	private readonly List<RowEntry> _row = new();
	private readonly List<CardBack> _enemyHand = new();
	private int _nextUid;
	private int _nextPlayerSample;
	private int _nextEnemySample;
	private int _energy;
	private int _enemyEnergy;
	private int _round;
	private int _playerHp;
	private int _enemyHp;
	private int _playerShield;
	private int _enemyShield;
	private BattleResult _result;

	public Task<RunState> StartRunAsync(long seed)
	{
		_nextUid = 0;
		_nextPlayerSample = 0;
		_nextEnemySample = 0;
		_energy = 2;
		_enemyEnergy = 0;
		_round = 1;
		_result = BattleResult.Ongoing;
		_playerHp = PlayerMaxHp;
		_enemyHp = EnemyMaxHp;
		_playerShield = 0;
		_enemyShield = 0;
		_hand.Clear();
		_row.Clear();
		_enemyHand.Clear();
		DrawPlayerCards(StartHand);
		DrawEnemyBacks(StartHand);
		return Task.FromResult(new RunState { SessionId = MockSessionId, Battle = BuildState() });
	}

	public Task<TurnResult> PlayCardAsync(string sessionId, int cardUid, bool connect = false, ProtoColor tabColor = ProtoColor.Unspecified)
	{
		if (sessionId != MockSessionId)
			return Fail<TurnResult>(StatusCode.NotFound, "session id does not match");
		if (_result != BattleResult.Ongoing)
			return Fail<TurnResult>(StatusCode.FailedPrecondition, "battle is over");

		int handIndex = _hand.FindIndex(c => c.Uid == cardUid);
		if (handIndex < 0)
			return Fail<TurnResult>(StatusCode.InvalidArgument, "no such card in hand");

		var options = BuildPlayOptions()
			.Where(o => o.CardUid == cardUid && o.Connect == connect)
			.Where(o => !connect || tabColor == ProtoColor.Unspecified || o.TabColor == tabColor)
			.ToList();
		if (options.Count != 1)
			return Fail<TurnResult>(StatusCode.FailedPrecondition, "this card cannot be played like that now");

		var option = options[0];
		var card = _hand[handIndex];
		var previous = _row.LastOrDefault();
		Tab tab = connect ? new Tab { Color = option.TabColor, Value = option.TabValue } : null;

		_hand.RemoveAt(handIndex);
		_row.Add(new RowEntry(card, option.Cost, handIndex, tab));
		_energy -= option.Cost;

		var result = new TurnResult();
		result.Events.Add(new Event { CardPlayed = new CardPlayed { ByPlayer = true, Card = card } });
		if (tab != null)
			result.Events.Add(new Event { TabActivated = new TabActivated { CardUid = previous.Card.Uid, Tab = tab } });
		result.Events.Add(new Event { EnergyChanged = new EnergyChanged { Player = true, Value = _energy } });
		result.State = BuildState();
		return Task.FromResult(result);
	}

	public Task<TurnResult> UndoCardAsync(string sessionId)
	{
		if (sessionId != MockSessionId)
			return Fail<TurnResult>(StatusCode.NotFound, "session id does not match");
		if (_result != BattleResult.Ongoing)
			return Fail<TurnResult>(StatusCode.FailedPrecondition, "battle is over");
		if (_row.Count == 0)
			return Fail<TurnResult>(StatusCode.FailedPrecondition, "there is no card to undo");

		var last = _row[^1];
		_row.RemoveAt(_row.Count - 1);
		int handIndex = Math.Min(last.HandIndex, _hand.Count);
		_hand.Insert(handIndex, last.Card);
		_energy += last.Paid;

		var result = new TurnResult();
		result.Events.Add(new Event
		{
			CardReturned = new CardReturned { Player = true, Card = last.Card, HandIndex = handIndex, Energy = _energy },
		});
		result.State = BuildState();
		return Task.FromResult(result);
	}

	public Task<TurnResult> EndTurnAsync(string sessionId)
	{
		if (sessionId != MockSessionId)
			return Fail<TurnResult>(StatusCode.NotFound, "session id does not match");
		if (_result != BattleResult.Ongoing)
			return Fail<TurnResult>(StatusCode.FailedPrecondition, "battle is over");

		var result = new TurnResult();

		var attack = BuildRowPreview();
		if (attack.Damage > 0)
		{
			result.Events.Add(new Event { Damage = Hit(false, attack.Damage) });
			if (_enemyHp == 0)
				return Finish(result, BattleResult.Won);
		}
		if (attack.Shield > 0)
		{
			_playerShield += attack.Shield;
			result.Events.Add(new Event { ShieldChanged = new ShieldChanged { Player = true, Value = _playerShield } });
		}
		var drawn = DrawPlayerCards(attack.Draw);
		if (drawn.Count > 0)
		{
			var cardsDrawn = new CardsDrawn { Player = true, Count = drawn.Count };
			cardsDrawn.Cards.Add(drawn);
			result.Events.Add(new Event { CardsDrawn = cardsDrawn });
		}

		if (_row.Count > 0)
		{
			var discarded = new CardsDiscarded { Player = true };
			discarded.CardUids.Add(_row.Select(e => e.Card.Uid));
			result.Events.Add(new Event { CardsDiscarded = discarded });
			_row.Clear();
		}

		result.Events.Add(new Event { TurnStarted = new TurnStarted { Player = false, Round = _round } });
		if (_enemyShield > 0)
		{
			_enemyShield = 0;
			result.Events.Add(new Event { ShieldChanged = new ShieldChanged { Player = false, Value = 0 } });
		}
		_enemyEnergy = TurnEnergy;
		result.Events.Add(new Event { EnergyChanged = new EnergyChanged { Player = false, Value = _enemyEnergy } });

		ProtoCard enemyCard = null;
		if (_enemyHand.Count > 0)
		{
			enemyCard = EnemyCardFor(_enemyHand[0]);
			_enemyHand.RemoveAt(0);
			_enemyEnergy -= enemyCard.Cost;
			result.Events.Add(new Event { CardPlayed = new CardPlayed { ByPlayer = false, Card = enemyCard } });
			result.Events.Add(new Event { EnergyChanged = new EnergyChanged { Player = false, Value = _enemyEnergy } });

			if (enemyCard.Damage > 0)
			{
				result.Events.Add(new Event { Damage = Hit(true, enemyCard.Damage) });
				if (_playerHp == 0)
					return Finish(result, BattleResult.Lost);
			}
			if (enemyCard.Shield > 0)
			{
				_enemyShield += enemyCard.Shield;
				result.Events.Add(new Event { ShieldChanged = new ShieldChanged { Player = false, Value = _enemyShield } });
			}
		}

		var backs = DrawEnemyBacks(TurnDraw + (enemyCard?.Draw ?? 0));
		if (backs.Count > 0)
		{
			var enemyDrawn = new CardsDrawn { Player = false, Count = backs.Count };
			enemyDrawn.Backs.Add(backs);
			result.Events.Add(new Event { CardsDrawn = enemyDrawn });
		}
		if (enemyCard != null)
		{
			var enemyDiscarded = new CardsDiscarded { Player = false };
			enemyDiscarded.CardUids.Add(enemyCard.Uid);
			result.Events.Add(new Event { CardsDiscarded = enemyDiscarded });
		}

		_round++;
		result.Events.Add(new Event { TurnStarted = new TurnStarted { Player = true, Round = _round } });
		if (_playerShield > 0)
		{
			_playerShield = 0;
			result.Events.Add(new Event { ShieldChanged = new ShieldChanged { Player = true, Value = 0 } });
		}
		_energy = TurnEnergy;
		result.Events.Add(new Event { EnergyChanged = new EnergyChanged { Player = true, Value = _energy } });

		result.State = BuildState();
		return Task.FromResult(result);
	}

	private Task<TurnResult> Finish(TurnResult result, BattleResult outcome)
	{
		_result = outcome;
		result.Events.Add(new Event { BattleEnded = new BattleEnded { Result = outcome } });
		result.State = BuildState();
		return Task.FromResult(result);
	}

	public void Dispose() { }

	private Damage Hit(bool toPlayer, int amount)
	{
		int shield = toPlayer ? _playerShield : _enemyShield;
		int hp = toPlayer ? _playerHp : _enemyHp;
		int absorbed = Math.Min(shield, amount);
		shield -= absorbed;
		hp = Math.Max(0, hp - (amount - absorbed));

		if (toPlayer)
		{
			_playerShield = shield;
			_playerHp = hp;
		}
		else
		{
			_enemyShield = shield;
			_enemyHp = hp;
		}

		return new Damage
		{
			ToPlayer = toPlayer, Amount = amount, Absorbed = absorbed, Hp = hp, Shield = shield,
			Source = DamageSource.Attack,
		};
	}

	private List<PlayOption> BuildPlayOptions()
	{
		var options = new List<PlayOption>();
		if (_result != BattleResult.Ongoing)
			return options;

		var previous = _row.LastOrDefault()?.Card;
		foreach (var card in _hand)
		{
			if (card.Cost <= _energy)
				options.Add(new PlayOption { CardUid = card.Uid, Connect = false, Cost = card.Cost });

			if (previous == null)
				continue;
			int connectedCost = Math.Max(0, card.Cost - 1);
			if (connectedCost > _energy)
				continue;
			foreach (var tab in previous.Tabs.Where(t => card.Colors.Contains(t.Color)))
			{
				options.Add(new PlayOption
				{
					CardUid = card.Uid, Connect = true, TabColor = tab.Color, TabValue = tab.Value, Cost = connectedCost,
				});
			}
		}
		return options;
	}

	private RowPreview BuildRowPreview()
	{
		var preview = new RowPreview { Draw = TurnDraw };
		foreach (var entry in _row)
		{
			preview.Damage += entry.Card.Damage;
			preview.Shield += entry.Card.Shield;
			preview.Draw += entry.Card.Draw;

			if (entry.ActivatedTab == null)
				continue;
			switch (entry.ActivatedTab.Color)
			{
				case ProtoColor.Red:
					preview.Damage += entry.ActivatedTab.Value;
					break;
				case ProtoColor.Green:
					preview.Shield += entry.ActivatedTab.Value;
					break;
				case ProtoColor.Blue:
					preview.Draw += entry.ActivatedTab.Value;
					break;
			}
		}
		return preview;
	}

	private List<ProtoCard> DrawPlayerCards(int count)
	{
		var drawn = new List<ProtoCard>();
		while (drawn.Count < count && _hand.Count < MaxHand)
		{
			var card = PlayerSamples[_nextPlayerSample++ % PlayerSamples.Length].Clone();
			card.Uid = _nextUid++;
			_hand.Add(card);
			drawn.Add(card);
		}
		return drawn;
	}

	private List<CardBack> DrawEnemyBacks(int count)
	{
		var drawn = new List<CardBack>();
		while (drawn.Count < count && _enemyHand.Count < MaxHand)
		{
			var back = new CardBack();
			back.Colors.Add(EnemyBackSamples[_nextEnemySample++ % EnemyBackSamples.Length]);
			_enemyHand.Add(back);
			drawn.Add(back);
		}
		return drawn;
	}

	private ProtoCard EnemyCardFor(CardBack back)
	{
		var first = back.Colors.Count > 0 ? back.Colors[0] : ProtoColor.Red;
		var card = first switch
		{
			ProtoColor.Green => new ProtoCard { DefId = "block", Name = "Block", Cost = 1, Shield = 4 },
			ProtoColor.Blue => new ProtoCard { DefId = "ponder", Name = "Ponder", Cost = 1, Draw = 2 },
			_ => new ProtoCard { DefId = "strike", Name = "Strike", Cost = 1, Damage = EnemyStrikeDamage },
		};
		card.Uid = _nextUid++;
		card.Colors.Add(back.Colors);
		return card;
	}

	private BattleState BuildState()
	{
		var state = new BattleState
		{
			Round = _round,
			Result = _result,
			Player = new Side { Hp = _playerHp, MaxHp = PlayerMaxHp, Shield = _playerShield, Energy = _energy, DeckCount = 7 },
			Enemy = new Side { Hp = _enemyHp, MaxHp = EnemyMaxHp, Shield = _enemyShield, Energy = _enemyEnergy, DeckCount = 8 },
			RowPreview = BuildRowPreview(),
			CanUndo = _result == BattleResult.Ongoing && _row.Count > 0,
		};
		state.Hand.Add(_hand);
		state.Row.Add(_row.Select(e => e.Card));
		state.EnemyHand.Add(_enemyHand);
		state.PlayOptions.Add(BuildPlayOptions());
		return state;
	}

	private static Task<T> Fail<T>(StatusCode code, string detail) =>
		Task.FromException<T>(new RpcException(new Status(code, detail)));
}
