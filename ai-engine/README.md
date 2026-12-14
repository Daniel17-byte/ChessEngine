
## Cute Chess: Miguel policy-only evaluation

From `ai-engine`, run:

```sh
./venv/bin/python cutechess_elo.py
```

Defaults: Miguel V2, **top_n=1 / depth=1**, no MCTS, 50 games against each
Stockfish UCI Elo target (1600, 1800, 2000, 2200), 120+1 time control and four
concurrent games. Each engine uses one CPU thread; model inference is forced to
CPU. The included 12-opening suite is played in color-reversed pairs. Supply a
larger PGN suite with `--openings` for a broader evaluation.

Results go to a new `cutechess_runs/<timestamp>/` folder: PGNs, logs, exact command
arguments and `summary.json`. Capped, crashed, timed-out or otherwise nonterminal
positions are excluded from the strength estimate, even if Cute Chess assigns a
result. Consult the excluded count: many exclusions make the estimate unreliable.
The reported strength is relative to Stockfish's UCI Elo targets under the chosen
conditions, not a measured Lichess/FIDE rating. No rated online games are played.

```sh
./venv/bin/python cutechess_elo.py --elos 1800 2000 2200 --games 100 --concurrency 4
./venv/bin/python cutechess_elo.py --dry-run
```

Local CLI: `tools/cutechess/cutechess-cli`, compiled from the official Cute Chess
v1.5.1 source (commit 45e923949e43570886c0ad3392f514e743839c6b) with the installed
Homebrew Qt. It depends on that Qt installation. Use `--cutechess /path/to/cli`
on another machine. The binary and results are excluded from Git/Docker.
The UCI adapter is `miguel_uci.py`; its stdout is reserved for UCI messages.
