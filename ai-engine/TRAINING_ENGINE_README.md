# Training Engine Fast Path

This training-only path decouples self-play from API game payload logic.

## What changed

- Added `TrainingGame` in `TrainingGame.py`.
- `MirrorMatch.py` now uses `TrainingGame` for self-play loops.
- Self-play move application uses `make_move_fast(...)` (minimal validation + push).
- Draw-claim checks are disabled in training loop game-over/result checks for speed.

## Why

Training throughput is limited by per-move overhead. The training loop only needs:

- a legal move application,
- game termination check,
- final result string.

Everything else is unnecessary overhead for self-play generation.

## Quick smoke test

```bash
cd /Users/daniellungu/Desktop/ChessEngine/ChessEngine/ai-engine
source venv/bin/activate
python training_fast_smoke.py
```

## Run mirror training

```bash
cd /Users/daniellungu/Desktop/ChessEngine/ChessEngine/ai-engine
source venv/bin/activate
python MirrorMatch.py --epochs 1 --games-per-epoch 20 --max-moves 80 --white-strategy model --black-strategy model --fen-type endgames
```

## Also applied to ArchiveAlpha

`ArchiveAlpha.py` now supports a training throughput mode:

- default mode is `--training-only` (skip accuracy metric computation in batch loop),
- optional `--full-metrics` keeps full accuracy stats.

This means both training pipelines are optimized:

- `MirrorMatch.py` -> fast `TrainingGame` self-play,
- `ArchiveAlpha.py` -> fast metric-light training loop.

## Corecții de calitate — 8 decembrie 2026

- Self-play păstrează distribuția completă a vizitelor MCTS ca țintă policy,
  inclusiv după trecerea la alegerea deterministă a mutării jucate.
- Partidele întrerupte la limita de plies au rezultatul `*` și ținta value `None`.
  Sunt folosite pentru policy, dar nu sunt etichetate fals drept remiză.
- Gating folosește aceleași deschideri pentru ambele culori în fiecare pereche.
  Partidele neterminate nu primesc punctaj; orice asemenea partidă blochează
  promovarea în acea evaluare. Mărește max-plies dacă evaluarea rămâne neconcludentă.
- Respingerea candidatului restaurează campionul și golește starea Adam.
- Seed explicit și colectare ordonată a rezultatelor workerilor. Reproductibilitatea
  presupune aceeași configurație, inclusiv numărul de workeri și mediul de execuție.
- MCTS folosește softmax stabil pe scorurile mutărilor legale.
- Trainerul Stockfish acceptă ieșirea policy+value, verifică legalitatea etichetelor
  și oprește rularea dacă motorul live lipsește, fără etichete artificiale index 0.
- Docker include Stockfish Linux; `STOCKFISH_PATH` poate selecta alt executabil.
- Rulările pornite din Admin salvează self-play, Stockfish și ArchiveAlpha în
  directorul propriu, inițializat din modelul activ. Publicarea automată în modelul
  folosit de joc este evitată; promovarea din UI rămâne disponibilă pentru CSV.

Verificări reale scurte: self-play cu doi workeri, policy update pe partide capped,
value loss zero pentru acestea, gating neconcludent fără promovare; o epocă de
training pe patru etichete legale în format Stockfish. Aceste verificări confirmă
funcționarea, nu o creștere măsurată a Elo. Pentru evaluarea forței este necesară o
rulare suficient de lungă și un benchmark separat.
