using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading.Tasks;
using Godot;
using Salon.Proto;
using ProtoCard = Salon.Proto.Card;
using ProtoSide = Salon.Proto.Side;
using Grpc.Core;
using ProtoEvent = Salon.Proto.Event;
using ProtoColor = Salon.Proto.Color;

public partial class Table : Control
{
	// CARD SCENE
	[Export] public PackedScene CardScene { get; set; }
	[Export] public PackedScene BattleEndScreenScene { get; set; }
	// SERVER
	[Export] public bool UseMock {  get; set; } = true;
	[Export] public string ServerAddress { get; set; } = "http://127.0.0.1:50051";

	// Pause after each event so the player can follow what happens
	[Export] public float EventDelay { get; set;} = 0.3f;
	[Export] public float EndScreenDelay { get; set; } = 0.6f;

	// Emitted when the BattleEnded event is played
	[Signal] public delegate void BattleFinishedEventHandler(int result);

	// Animation duration
	[Export] public float AnimDuration { get; set; } = 0.3f;

	// PLAYER AND ENEMY STATS
	private Control _playerStatsPanel;
	private Label _playerHpLabel;
	private Label _playerShieldLabel;
	private Label _playerEnergyLabel;
	private int _playerMaxHp = 50;

	private Control _enemyStatsPanel;
	private Label _enemyNameLabel;
	private Label _enemyHpLabel;
	private Label _enemyShieldLabel;
	private Label _enemyEnergyLabel;
	private int _enemyMaxHp = 30;
	private Label _roundLabel;

	// DECK AND DISCARD PILE AND ATTACK BUTTON
	private Button _deckPileButton;
	private Button _discardPileButton;
	private Button _attackButton;

	// PLAYER AND ENEMY HANDS
	private HBoxContainer _playerHandContainer;
	private HBoxContainer _enemyHandContainer;
	private HBoxContainer _rowContainer;
	
	// TURN PREVIEW
	private Label _damagePreviewLabel;
	private Label _shieldPreviewLabel;
	private Label _drawPreviewLabel;

	// PLAY OPTIONS
	private readonly List<PlayOption> _playOptions = new();
	private Label _dropHintLabel;
	private const float DropHintWidth = 320f;
	private const float DropHintGap = 8f;
	private const string UndoHintText = "Click to take back";
	private static readonly Godot.Color DropHintOk = new("ffffff");
	private static readonly Godot.Color DropHintBlocked = new("ff6b6b");

	private enum DropTarget {None, NewChain, Connect }

	// SESSION
	private IGameService _service;
	private string _sessionId = "";
	private EventQueue _events;
	private bool _battleOver;
	private bool _endScreenShown;
	private BattleEndScreen _battleEndScreen;
	private readonly HashSet<int> _connectedCardUids = new();

	public bool IsBusy => _events?.IsBusy ?? false;
	public bool IsBattleOver => _battleOver;

	//Input
	//True from sending a request until its response has been played
	private bool _requestPending;

	//Player can act only when no request is waiting
	private bool CanAct => !_requestPending && !IsBusy && !_battleOver;

	//From the last state: the server allows taking back the last card in row
	private bool _canUndo;

	//Player always start game
	private bool _isPlayerTurn = true;

	// Ready
	public override async void _Ready()
	{
		CardScene ??= GD.Load<PackedScene>("res://card.tscn");
		BattleEndScreenScene ??= GD.Load<PackedScene>("res://battle_end_screen.tscn");

		_playerStatsPanel    = GetNode<Control>("BottomBar/PlayerStats");
		_playerHpLabel       = GetNode<Label>("BottomBar/PlayerStats/StatsVBox/HpLabel");
		_playerShieldLabel   = GetNode<Label>("BottomBar/PlayerStats/StatsVBox/ShieldLabel");
		_playerEnergyLabel   = GetNode<Label>("BottomBar/PlayerStats/StatsVBox/EnergyLabel");

		_enemyStatsPanel     = GetNode<Control>("TopBar/EnemyStats");
		_enemyNameLabel      = GetNode<Label>("TopBar/EnemyStats/EnemyStatsVBox/EnemyNameLabel");
		_enemyHpLabel        = GetNode<Label>("TopBar/EnemyStats/EnemyStatsVBox/EnemyHpLabel");
		_enemyShieldLabel    = GetNode<Label>("TopBar/EnemyStats/EnemyStatsVBox/EnemyShieldLabel");
		_enemyEnergyLabel    = GetNode<Label>("TopBar/EnemyStats/EnemyStatsVBox/EnemyEnergyLabel");
		_roundLabel          = GetNode<Label>("TopBar/RoundPanel/RoundLabel");

		_deckPileButton      = GetNode<Button>("MiddleArea/DeckPile");
		_discardPileButton   = GetNode<Button>("MiddleArea/DiscardPile");
		_attackButton        = GetNode<Button>("MiddleArea/AttackButton");
		_attackButton.Pressed += OnAttackPressed;

		_playerHandContainer = GetNode<HBoxContainer>("BottomBar/PlayerHand");
		_enemyHandContainer  = GetNode<HBoxContainer>("TopBar/EnemyHand");
		_rowContainer        = GetNode<HBoxContainer>("MiddleArea/RowContainer");
		_damagePreviewLabel  = GetNode<Label>("BottomBar/TurnPreview/PreviewVBox/DamagePreviewLabel");
		_shieldPreviewLabel  = GetNode<Label>("BottomBar/TurnPreview/PreviewVBox/ShieldPreviewLabel");
		_drawPreviewLabel    = GetNode<Label>("BottomBar/TurnPreview/PreviewVBox/DrawPreviewLabel");
		_dropHintLabel = CreateDropHintLabel();

		_events = new EventQueue(PlayEventAsync, UpdateState);
		_events.Idle += RefreshInput;

		_battleEndScreen = BattleEndScreenScene.Instantiate<BattleEndScreen>();
		AddChild(_battleEndScreen);
		_battleEndScreen.PlayAgainPressed += OnPlayAgainPressed;

		// SERVICE: mock (no Python) or real gRPC server
		_service = UseMock ? new MockGameService() : new GrpcGameService(ServerAddress);
		try
		{
			var run = await _service.StartRunAsync(42);
			_sessionId = run.SessionId;
			UpdateState(run.Battle);
		}
		catch (RpcException ex)
		{
			GD.PushError($"StartRun failed: {ex.StatusCode} {ex.Status.Detail}");
		}
	}

	public override void _ExitTree()
	{
		_service?.Dispose();
		_service = null;
	}

	public Task ShowTurnResultAsync(TurnResult result) => _events.EnqueueAsync(result);

	// Player input
	// drop on the last card in the row = connect it; drop anywhere else on the row = start a new chain
	//click = play without a connection
	private async void OnHandCardClicked(int cardUid)
	{
		var option = FindPlayOption(cardUid, connect: false);
		if (option != null)
			await TryPlayCardAsync(option);
		else
			ReturnCardsToHand();
	}

	private async void OnHandCardDropped(int cardUid, Vector2 globalPosition)
	{
		_dropHintLabel.Visible = false;
		var target = GetDropTarget(GetGlobalMousePosition());
		var option = target == DropTarget.None ? null : FindPlayOption(cardUid, target == DropTarget.Connect);
		if(option == null)
		{
			ReturnCardsToHand();
			return;
		}

		await TryPlayCardAsync(option);
	}

	private async Task TryPlayCardAsync(PlayOption option)
	{
		bool played = await RunRequestAsync(() => _service.PlayCardAsync(_sessionId, option.CardUid, option.Connect, option.TabColor));
		if(!played)
			ReturnCardsToHand();
	}

	// click on the last card in the row = take it back to the hand
	private async void OnRowCardClicked(int cardUid)
	{
		if (!_canUndo || LastRowCard()?.CardUid != cardUid)
		{
			ReturnCardsToRow();
			return;
		}

		bool undone = await RunRequestAsync(() => _service.UndoCardAsync(_sessionId));
		if (!undone)
			ReturnCardsToRow();
	}

	// a row card dragged anywhere goes back to its place
	private void OnRowCardDropped(int cardUid, Vector2 globalPosition) => ReturnCardsToRow();

	private DropTarget GetDropTarget(Vector2 mouse)
	{
		if(!_rowContainer.GetGlobalRect().HasPoint(mouse))
			return DropTarget.None;

			var last = LastRowCard();
			return last != null && last.GetGlobalRect().HasPoint(mouse) ? DropTarget.Connect : DropTarget.NewChain;
	}

	private Card LastRowCard() => _rowContainer.GetChildren().OfType<Card>().LastOrDefault();

	// until F14 (S5) first option from the server is used, later player will be able to choose which tab to use
	private PlayOption FindPlayOption(int cardUid, bool connect) => _playOptions.FirstOrDefault(o => o.CardUid == cardUid && o.Connect == connect);

	// DROP HINT
	public override void _Process(double delta) => UpdateDropHint();

		private void UpdateDropHint()
	{
		var dragged = _playerHandContainer.GetChildren().OfType<Card>().FirstOrDefault(c => c.IsDragging);
		var target = dragged != null && CanAct ? GetDropTarget(GetGlobalMousePosition()) : DropTarget.None;
		if (target == DropTarget.None)
		{
			// no card is dragged over the row: show the undo hint when the last card is highlighted
			var last = LastRowCard();
			if (last != null && last.IsUndoHighlighted)
				ShowHint(last, UndoHintText, DropHintOk);
			else
				_dropHintLabel.Visible = false;
			return;
		}

		var option = FindPlayOption(dragged.CardUid, target == DropTarget.Connect);
		Control anchor = target == DropTarget.Connect ? LastRowCard() : dragged;
		ShowHint(anchor, DropHintText(option), option != null ? DropHintOk : DropHintBlocked);
	}

	private void ShowHint(Control anchor, string text, Godot.Color color)
	{
		_dropHintLabel.Text = text;
		_dropHintLabel.SelfModulate = color;
		_dropHintLabel.GlobalPosition = anchor.GlobalPosition + new Vector2((anchor.Size.X - DropHintWidth) / 2, -_dropHintLabel.Size.Y - DropHintGap);
		_dropHintLabel.Visible = true;
	}

	private static string DropHintText(PlayOption option)
	{
		if(option == null)
			return "Cannot play here";
		return option.Connect ? $"Connects: {option.TabColor} +{option.TabValue}, cost {option.Cost}" : $"New chain, cost {option.Cost}";
	}

	private Label CreateDropHintLabel()
	{
		var label = new Label
		{
			Visible = false,
			MouseFilter = MouseFilterEnum.Ignore,
			HorizontalAlignment = HorizontalAlignment.Center,
			CustomMinimumSize = new Vector2(DropHintWidth, 0),
		};
		label.AddThemeFontSizeOverride("font_size", 18);
		label.AddThemeColorOverride("font_color", Godot.Colors.White);
		label.AddThemeConstantOverride("outline_size", 6);
		label.AddThemeColorOverride("font_outline_color", Godot.Colors.Black);
		AddChild(label);
		return label;
	}

	// Attack. the server resolver the row and plays enemy turn (EndTurn).
	private async void OnAttackPressed() 
	{
		if (!CanAct) return;

		_isPlayerTurn = false;
		bool ended = await RunRequestAsync(() => _service.EndTurnAsync(_sessionId));
		if (!ended)
		{
			_isPlayerTurn = true;
			RefreshInput();
		}
	}

	private async Task<bool> RunRequestAsync(Func<Task<TurnResult>> request)
	{
		if (!CanAct)
			return false;

		_requestPending = true;
		RefreshInput();
		try
		{
			var result = await request();
			await ShowTurnResultAsync(result);
			return true;
		}
		catch (RpcException ex)
		{
			GD.PushWarning($"Server rejected the move: {ex.StatusCode} {ex.Status.Detail}");
			return false;
		}
		finally
		{
			_requestPending = false;
			RefreshInput();
		}
	}

	private void ReturnCardsToRow() => _rowContainer.QueueSort();

	// A dragged card stays where it was dropped; sorting puts every card back to its place in a row.
	private void ReturnCardsToHand() => _playerHandContainer.QueueSort();

	// locks or unlocks the attack button and the cards in hand
	private void RefreshInput()
	{
		bool canAct = CanAct;
		_attackButton.Disabled = !canAct;
		foreach(var card in _playerHandContainer.GetChildren().OfType<Card>())
		{
			bool playable = IsCardPlayable(card.CardUid);
			card.SetPlayable(playable);
			card.MouseFilter = canAct && playable ? MouseFilterEnum.Stop: MouseFilterEnum.Ignore;
		}
		// only the last card in the row reacts to the mouse, and only when undo is allowed
		var lastRowCard = LastRowCard();
		foreach (var card in _rowContainer.GetChildren().OfType<Card>())
		{
			bool canTakeBack = canAct && _canUndo && card == lastRowCard;
			card.MouseFilter = canTakeBack ? MouseFilterEnum.Stop : MouseFilterEnum.Ignore;
			card.SetCanTakeBack(canTakeBack);
		}
	}

	private bool IsCardPlayable(int cardUid) => _isPlayerTurn && _playOptions.Any(o => o.CardUid == cardUid);

	// UPDATE STATE
	public void UpdateState(BattleState state)
	{
		if (state == null) return;

		_battleOver = state.Result != BattleResult.Ongoing;
		_playOptions.Clear();
		_playOptions.AddRange(state.PlayOptions);
		_canUndo = state.CanUndo;
		UpdateStats(state);
		UpdateRowPreview(state.RowPreview);
		UpdateCards(state);
		RefreshInput();

		if (_battleOver && !_endScreenShown)
		{
			_endScreenShown = true;
			ShowEndScreenAfterDelayAsync(state);
		}
	}

	private async void ShowEndScreenAfterDelayAsync(BattleState state)
	{
		if (EndScreenDelay > 0)
			await ToSignal(GetTree().CreateTimer(EndScreenDelay), SceneTreeTimer.SignalName.Timeout);

		if (!IsInstanceValid(this) || !_battleOver)
			return;

		_battleEndScreen.ShowResult(state.Result, state);
	}

	private void OnPlayAgainPressed() => GetTree().ReloadCurrentScene();

	// PLAY ONE EVENT
	private async Task PlayEventAsync(ProtoEvent e)
	{
		GD.Print($"[event] {e}");

		bool animated = false;

		switch (e.KindCase)
		{
			case ProtoEvent.KindOneofCase.CardPlayed:
				await OnCardPlayedAsync(e.CardPlayed);
				animated = true;
				break;
			case ProtoEvent.KindOneofCase.Damage:
				await OnDamageAsync(e.Damage);
				animated = true;
				break;
			case ProtoEvent.KindOneofCase.ShieldChanged:
				await OnShieldChangedAsync(e.ShieldChanged);
				animated = true;
				break;
			case ProtoEvent.KindOneofCase.EnergyChanged:
				SetEnergyLabel(e.EnergyChanged.Player, e.EnergyChanged.Value);
				break;
			case ProtoEvent.KindOneofCase.CardsDiscarded:
				RemoveFromRow(e.CardsDiscarded.CardUids);
				break;
			case ProtoEvent.KindOneofCase.CardsDrawn:
				OnCardsDrawn(e.CardsDrawn);
				break;
			case ProtoEvent.KindOneofCase.BattleEnded:
				_battleOver = true;
				EmitSignal(SignalName.BattleFinished, (int)e.BattleEnded.Result);
				break;
			case ProtoEvent.KindOneofCase.TabActivated:
				await OnTabActivatedAsync(e.TabActivated);
				animated = true;
				break;
			case ProtoEvent.KindOneofCase.CardReturned:
				OnCardReturned(e.CardReturned);
				break;
			case ProtoEvent.KindOneofCase.TurnStarted:
				_isPlayerTurn = e.TurnStarted.Player;
				_playOptions.Clear();
				RefreshInput();
				SetRoundLabel(e.TurnStarted.Round, _isPlayerTurn);
				break;
		}

		if (EventDelay > 0 && (!animated || AnimDuration <= 0))
			await ToSignal(GetTree().CreateTimer(EventDelay), SceneTreeTimer.SignalName.Timeout);
	}
	private async Task OnCardPlayedAsync(CardPlayed played)
	{
		if (played.Card == null) return;

		if (played.ByPlayer)
		{
			var inHand = FindCard(_playerHandContainer, played.Card.Uid);
			if (inHand != null)
				RemoveCardNode(_playerHandContainer, inHand);
		}
		else if (_enemyHandContainer.GetChildCount() > 0)
		{
			var match = FindCardBack(_enemyHandContainer, played.Card.Colors);
			RemoveCardNode(_enemyHandContainer, match ?? _enemyHandContainer.GetChild(0));
		}

		var card = AddRowCard(played.Card);

		if (AnimDuration > 0)
		{
			card.PivotOffset = card.CustomMinimumSize / 2;
			card.Scale = Vector2.One;
			card.Modulate = new Godot.Color(1, 1, 1, 0.7f);

			var tween = CreateTween();
			tween.SetParallel(true);
			tween.TweenProperty(card, "modulate:a", 1.0f, AnimDuration * 0.4f);
			tween.TweenProperty(card, "scale", new Vector2(1.2f, 1.2f), AnimDuration * 0.35f)
				.SetTrans(Tween.TransitionType.Cubic).SetEase(Tween.EaseType.Out);

			tween.Chain();
			tween.TweenProperty(card, "scale", Vector2.One, AnimDuration * 0.65f)
				.SetTrans(Tween.TransitionType.Back).SetEase(Tween.EaseType.Out);

			await ToSignal(tween, Tween.SignalName.Finished);
		}
	}

	// Cards in the row ignore the mouse; RefreshInput unlocks the last one when undo is allowed
	private Card AddRowCard(ProtoCard data)
	{
		var cardInstance = CardScene.Instantiate<Card>();
		_rowContainer.AddChild(cardInstance);
		cardInstance.SetCardData(data);
		cardInstance.SizeFlagsVertical = SizeFlags.ShrinkCenter;
		cardInstance.MouseFilter = MouseFilterEnum.Ignore;
		cardInstance.CardClicked += OnRowCardClicked;
		cardInstance.CardDropped += OnRowCardDropped;

		return cardInstance;
	}

	//the card goes back to its old place in the hand, energy comes from the event
	//row preview and play options come with the new state right after this event
	private void OnCardReturned(CardReturned returned)
	{
		if (!returned.Player || returned.Card == null) return;

		RemoveFromRow(new[] { returned.Card.Uid });
		var card = AddHandCard(returned.Card);
		int index = Math.Clamp(returned.HandIndex, 0, _playerHandContainer.GetChildCount() - 1);
		_playerHandContainer.MoveChild(card, index);
		SetEnergyLabel(true, returned.Energy);
	}

	private void RemoveFromRow(IEnumerable<int> cardUids)
	{
		foreach (var uid in cardUids)
		{
			_connectedCardUids.Remove(uid);
			var card = FindCard(_rowContainer, uid);
			if (card != null)
				RemoveCardNode(_rowContainer, card);
		}
	}

	private async Task OnDamageAsync(Damage damage)
	{
		var panel = damage.ToPlayer ? _playerStatsPanel : _enemyStatsPanel;
		var hpLabel = damage.ToPlayer ? _playerHpLabel : _enemyHpLabel;
		int maxHp = damage.ToPlayer ? _playerMaxHp : _enemyMaxHp;
		hpLabel.Text = $"HP: {damage.Hp} / {maxHp}";
		SetShieldLabel(damage.ToPlayer, damage.Shield);
		await FlashStatAsync(panel, hpLabel, new Godot.Color(2.5f, 0.7f, 0.7f, 1f), new Godot.Color("ff4444"));
	}

	private async Task OnShieldChangedAsync(ShieldChanged changed)
	{
		SetShieldLabel(changed.Player, changed.Value);
		var panel = changed.Player ? _playerStatsPanel : _enemyStatsPanel;
		var shieldLabel = changed.Player ? _playerShieldLabel : _enemyShieldLabel;
		await FlashStatAsync(panel, shieldLabel, new Godot.Color(0.7f, 1.4f, 2.5f, 1f), new Godot.Color("66b3ff"));
	}

	private async Task FlashStatAsync(Control panel, Label label, Godot.Color panelFlash, Godot.Color labelFlash)
	{
		if (AnimDuration <= 0) return;

		panel.Modulate = panelFlash;
		label.Modulate = labelFlash;
		var tween = CreateTween().SetParallel(true);
		tween.TweenProperty(panel, "modulate", Godot.Colors.White, AnimDuration);
		tween.TweenProperty(label, "modulate", Godot.Colors.White, AnimDuration);
		await ToSignal(tween, Tween.SignalName.Finished);
	}

	private void SetShieldLabel(bool player, int value)
	{
		var label = player ? _playerShieldLabel : _enemyShieldLabel;
		label.Text = $"Shield: {value}";
	}

	private void SetEnergyLabel(bool player, int value)
	{
		var label = player ? _playerEnergyLabel : _enemyEnergyLabel;
		label.Text = $"Energy: {value}";
	}

	private static Card FindCard(Node container, int uid) =>
		container.GetChildren().OfType<Card>().FirstOrDefault(c => c.CardUid == uid);
	
	private static Card FindCardBack(Node container, IReadOnlyList<ProtoColor> colors) =>
		container.GetChildren().OfType<Card>().FirstOrDefault(c => c.ShownColors.SequenceEqual(colors));


	private static void RemoveCardNode(Node container, Node card)
	{
		container.RemoveChild(card);
		card.QueueFree();
	}

	private void UpdateStats(BattleState state)
	{
		// PLAYER STATS
		_playerHpLabel.Text     = $"HP: {state.Player.Hp} / {state.Player.MaxHp}";
		_playerShieldLabel.Text = $"Shield: {state.Player.Shield}";
		_playerEnergyLabel.Text = $"Energy: {state.Player.Energy}";
		_playerMaxHp = state.Player.MaxHp;

		// DECK AND DISCARD PILE
		_deckPileButton.Text    = $"Deck\n({state.Player.DeckCount})";
		_discardPileButton.Text = $"Discard\n({state.Player.DiscardCount})";

		// ROUND
		SetRoundLabel(state.Round, _isPlayerTurn);

		// ENEMY STATS
		_enemyHpLabel.Text      = $"HP: {state.Enemy.Hp} / {state.Enemy.MaxHp}";
		_enemyShieldLabel.Text  = $"Shield: {state.Enemy.Shield}";
		_enemyNameLabel.Text    = "Bot";
		_enemyEnergyLabel.Text = $"Energy: {state.Enemy.Energy}";
		_enemyMaxHp  = state.Enemy.MaxHp;
	}

	// Server sums the row, the client only shows numbers
	// Draw is the count before the hand limit. Empty row shows "Draw: 3"
	private void UpdateRowPreview(RowPreview preview)
	{
		if(preview == null) return;

		_damagePreviewLabel.Text = $"Damage: {preview.Damage}";
		_shieldPreviewLabel.Text = $"Shield: {preview.Shield}";
		_drawPreviewLabel.Text = $"Draw: {preview.Draw}";
	}

	private void UpdateCards(BattleState state) { 
		ClearContainer(_playerHandContainer);
		ClearContainer(_enemyHandContainer);
		ClearContainer(_rowContainer);

		// PLAYER HAND
		foreach (var c in state.Hand)
			AddHandCard(c);
		
		// ENEMY HAND
		foreach (var b in state.EnemyHand) {
			AddEnemyCardBack(b);
		}

		// CARDS ON TABLE
		if (state.Row.Count == 0)
			_connectedCardUids.Clear();

		foreach (var c in state.Row)
		{
			AddRowCard(c);
		}
	}

	private Card AddHandCard(ProtoCard data)
	{
		var cardInstance = CardScene.Instantiate<Card>();
		_playerHandContainer.AddChild(cardInstance);
		cardInstance.SetCardData(data);
		cardInstance.SizeFlagsVertical = SizeFlags.ShrinkEnd;
		cardInstance.CardClicked += OnHandCardClicked;
		cardInstance.CardDropped += OnHandCardDropped;
		bool playable = IsCardPlayable(data.Uid);
		cardInstance.SetPlayable(playable);
		cardInstance.MouseFilter = CanAct && playable ? Control.MouseFilterEnum.Stop : Control.MouseFilterEnum.Ignore;
		return cardInstance;
	}

	private void OnCardsDrawn(CardsDrawn drawn)
	{
		if (drawn.Player) {
			foreach (var card in drawn.Cards)
				AddHandCard(card);
		}

		foreach (var back in drawn.Backs)
			AddEnemyCardBack(back);
	}

	private void AddEnemyCardBack(CardBack back)
	{
		var cardInstance = CardScene.Instantiate<Card>();
		_enemyHandContainer.AddChild(cardInstance);
		cardInstance.CustomMinimumSize = new Vector2(117, 162);
		cardInstance.SetCardBack(back);
	}

	private void ClearContainer(Node container) {
		foreach (Node card in container.GetChildren()) 
		{
			RemoveCardNode(container, card);
		}
	}

	private async Task OnTabActivatedAsync(TabActivated activated)
	{
		if (activated.Tab == null) return;

		var card = FindCard(_rowContainer, activated.CardUid);
		if (card == null) return;

		int leftIndex = card.GetIndex();
		int rightIndex = leftIndex + 1;
		var nextCard = rightIndex < _rowContainer.GetChildCount()
			? _rowContainer.GetChild(rightIndex) as Card
			: null;

		if (nextCard != null)
			_connectedCardUids.Add(nextCard.CardUid);

		if (AnimDuration <= 0) return;

		int chainStart = leftIndex;
		while (chainStart > 0 && _rowContainer.GetChild(chainStart) is Card curr && _connectedCardUids.Contains(curr.CardUid))
			chainStart--;

		int chainEnd = nextCard != null ? rightIndex : leftIndex;
		var tasks = new List<Task> { card.FlashTabAsync(activated.Tab.Color, AnimDuration) };
		for (int i = chainStart; i <= chainEnd; i++)
		{
			if (_rowContainer.GetChild(i) is Card chainCard)
				tasks.Add(chainCard.FlashConnectionAsync(activated.Tab.Color, AnimDuration));
		}

		await Task.WhenAll(tasks);
	}

	private void SetRoundLabel(int round, bool playerTurn) {
		_roundLabel.Text = $"Round {round}\n{(playerTurn ? "Your turn" : "Enemy turn")}";
		_roundLabel.Modulate = playerTurn ? new Godot.Color("ffffff") : new Godot.Color("#a11c1cff");
	}
}
