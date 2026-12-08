using System;
using System.Collections.Generic;
using System.Threading.Tasks;
using Salon.Proto;
using Xunit;
using ProtoEvent = Salon.Proto.Event;

namespace Tests;

public class EventQueueTests
{
	private static ProtoEvent Energy(int value) =>
		new ProtoEvent { EnergyChanged = new EnergyChanged { Player = true, Value = value } };

	private static TurnResult Result(int round, params ProtoEvent[] events)
	{
		var result = new TurnResult { State = new BattleState { Round = round } };
		result.Events.Add(events);
		return result;
	}

	[Fact]
	public async Task Plays_events_in_order_then_applies_state()
	{
		var log = new List<string>();
		var queue = new EventQueue(
			e => { log.Add($"event {e.EnergyChanged.Value}"); return Task.CompletedTask; },
			s => log.Add($"state {s.Round}"));

		await queue.EnqueueAsync(Result(1, Energy(3), Energy(2), Energy(1)));

		Assert.Equal(new[] { "event 3", "event 2", "event 1", "state 1" }, log);
		Assert.False(queue.IsBusy);
	}

	[Fact]
	public async Task Second_result_waits_until_first_is_finished()
	{
		var log = new List<string>();
		var animation = new TaskCompletionSource();
		var queue = new EventQueue(
			async e =>
			{
				log.Add($"event {e.EnergyChanged.Value}");
				if (e.EnergyChanged.Value == 1)
					await animation.Task;
			},
			s => log.Add($"state {s.Round}"));

		var first = queue.EnqueueAsync(Result(1, Energy(1)));
		var second = queue.EnqueueAsync(Result(2, Energy(2)));

		Assert.Equal(new[] { "event 1" }, log);
		Assert.True(queue.IsBusy);
		Assert.True(second.IsCompleted);

		animation.SetResult();
		await first;

		Assert.Equal(new[] { "event 1", "state 1", "event 2", "state 2" }, log);
		Assert.False(queue.IsBusy);
	}

	[Fact]
	public async Task Idle_is_raised_once_after_all_results()
	{
		var animation = new TaskCompletionSource();
		var idleCount = 0;
		var queue = new EventQueue(_ => animation.Task, _ => { });
		queue.Idle += () => idleCount++;

		var first = queue.EnqueueAsync(Result(1, Energy(1)));
		await queue.EnqueueAsync(Result(2, Energy(2)));
		Assert.Equal(0, idleCount);

		animation.SetResult();
		await first;

		Assert.Equal(1, idleCount);
	}

	[Fact]
	public async Task Exception_clears_the_queue()
	{
		var log = new List<string>();
		var animation = new TaskCompletionSource();
		var queue = new EventQueue(
			async e =>
			{
				log.Add($"event {e.EnergyChanged.Value}");
				await animation.Task;
				if (e.EnergyChanged.Value == 1)
					throw new InvalidOperationException("animation failed");
			},
			s => log.Add($"state {s.Round}"));

		var first = queue.EnqueueAsync(Result(1, Energy(1)));
		await queue.EnqueueAsync(Result(2, Energy(2)));

		animation.SetResult();
		await Assert.ThrowsAsync<InvalidOperationException>(() => first);

		Assert.Equal(new[] { "event 1" }, log);
		Assert.False(queue.IsBusy);

		await queue.EnqueueAsync(Result(3, Energy(3)));
		Assert.Equal(new[] { "event 1", "event 3", "state 3" }, log);
	}

	[Fact]
	public async Task Null_result_is_ignored()
	{
		var calls = 0;
		var idleCount = 0;
		var queue = new EventQueue(_ => { calls++; return Task.CompletedTask; }, _ => calls++);
		queue.Idle += () => idleCount++;

		await queue.EnqueueAsync(null);

		Assert.Equal(0, calls);
		Assert.Equal(0, idleCount);
		Assert.False(queue.IsBusy);
	}
}