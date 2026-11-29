using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading.Tasks;
using Godot;
using Salon.Proto;

public partial class BattleEndScreen : Control
{
    [Signal] public delegate void PlayAgainPressedEventHandler();

    private Label _resultLabel;
    private Label _summaryLabel;
    private Button _playAgainButton;
    private Button _quitButton;
    private StyleBoxFlat _panelStyle;

    public override void _Ready() 
    {
        _resultLabel = GetNode<Label>("%ResultLabel");
        _summaryLabel = GetNode<Label>("%SummaryLabel");
        _playAgainButton = GetNode<Button>("%PlayAgainButton");
        _quitButton = GetNode<Button>("%QuitButton");
        var panel = GetNode<PanelContainer>("%PanelContainer");
        _panelStyle = panel.GetThemeStylebox("panel").Duplicate() as StyleBoxFlat;
        panel.AddThemeStyleboxOverride("panel", _panelStyle);   

        _playAgainButton.Pressed += () => EmitSignal(SignalName.PlayAgainPressed);
        _quitButton.Pressed += () => GetTree().Quit();

        Hide();
    }
    public void ShowResult(BattleResult result, BattleState state)
    {
        if (result == BattleResult.Won) 
        {
            _resultLabel.Text = "VICTORY";
            _summaryLabel.Text = $"Remaining HP: {state.Player.Hp}/{state.Player.MaxHp}";
            _panelStyle.BgColor = new Godot.Color("19BF22");
            _panelStyle.BorderColor = new Godot.Color("0B8511");            
        }
        else 
        {
            _resultLabel.Text = "DEFEAT";
            _summaryLabel.Text = $"Enemy remaining HP: {state.Enemy.Hp}/{state.Enemy.MaxHp}";
            _panelStyle.BgColor = new Godot.Color("C23F27");
            _panelStyle.BorderColor = new Godot.Color("8A1A04");
        }
        Show();
    }

    

}