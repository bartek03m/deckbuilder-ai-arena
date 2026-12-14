# deckbuilder-ai-arena
2D deckbuilder where you duel 5 AI automatons, from rule-based to ISMCTS and RL. Python engine + C# client over gRPC

## Repository structure

| Folder    | Contents |
|-----------|----------|
| `/server` | Python server: game rules, AI automatons, gRPC server |
| `/client` | 2D client in Godot 4 (C#) |
| `/proto`  | gRPC contract (`.proto`), changes approved by Kacper and Oliwier |
| `/data`   | card and deck data (JSON) |
| `/docs`   | documentation: rules, prototype notes, reports |

## Workflow

- Tasks: YouTrack, board **DAA Scrum**
- Branches: `DAA-<number>-<short-description>`, e.g. `DAA-70-legal-actions`
- Commit messages and PR titles start with `DAA-<number>`
- `main` is protected: every change goes through a pull request with a review and green CI

## Text mode

Play a battle in the terminal (from the `server/` folder):

```
python -m salon.text_mode --automaton cog --seed 7
```

`--seed` is optional (a random seed is printed). `--watch` lets two automata play each other, `--debug` prints the full state. `--player-hp` and `--enemy-hp` set the starting HP (default 50/30, or 30/30 with `--watch`). Colors are on in a terminal; `--no-color` (or the `NO_COLOR` variable) turns them off. `--log-dir` saves the battle, see [Battle logs](#battle-logs).

## Engine benchmark

Measure the engine speed (from the `server/` folder):

```
python -m salon.bench
```

It prints state copies, `apply` calls and whole Cog–Cog battles per second. `--copies`, `--applies` and `--battles` set how many of each to run, and `--seed` sets which battles are played. The rates depend on the machine, so compare runs made on the same one. `--log-dir` saves the timed battles, and their rate then includes writing the files.

## Battle logs

Battles can be saved as JSONL, one file per battle. Logging is off by default:

- arena, text mode and benchmark: add `--log-dir`, e.g. `python -m salon.arena --a cog --b custodian --games 10 --log-dir logs`
- gRPC server: set the `SALON_LOG_DIR` variable to a folder before starting it

The folder is created if it is missing, and git ignores folders named `logs`. The format is described at the top of `server/salon/game_log.py`; `replay` from the same module plays a saved battle again, as long as its cards have not changed.
