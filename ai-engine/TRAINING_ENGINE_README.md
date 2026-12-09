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

### Mirror Match: CPU parallelism

Mirror Match keeps a pool of self-play processes alive across epochs. Games are
scheduled individually, with deterministic per-game seeds and ordered replay
collection. Workers load a shared snapshot once per epoch; the parent updates
that snapshot only after all games finish. Optimization and promotion gating
still run in the parent process.

Admin exposes **Parallel games** (`0` = automatic) and **CPU threads per game**
(default `1`). CLI equivalents are `--workers N --worker-threads 1`; omit
`--workers` for automatic CPU sizing. `--threads N` separately controls the
optimizer and serial gating. Automatic sizing respects CPU affinity and cgroup
v2 quotas, including the CPU capacity allocated to Docker Desktop. Increasing
threads per game can reduce performance for this network's batch-one inference.
More workers also require more RAM for Python/PyTorch and each search cache.

Replay board planes use lossless uint8 storage (1,152 rather than 4,608 bytes per
position) and convert to float32 at the training batch boundary. Policy and value
targets keep their existing precision and semantics. Parallelism does not reduce
MCTS simulation counts or relax the model promotion criteria.

### ArchiveAlpha — archive de 2350+ Elo

Antrenare pe PGN, cu ambii jucători având minimum 2350 Elo:

```bash
./venv/bin/python ArchiveAlpha.py \
  --pgn lichess_2350plus.pgn --min-elo 2350 \
  --epochs 10 --batch-size 256 --chunk-size 100 \
  --device cpu --threads 4 --prefetch 2 \
  --lr 0.0003 --min-lr 0.00001 --warmup-steps 500 \
  --legal-mask --label-smoothing 0.05 --value-weight 1 \
  --val-fraction 0.05 --val-games 500 --val-max-positions 30000 \
  --checkpoint-every-chunks 10 \
  --model-path checkpoints/archivealpha_2350_v2.pth \
  --checkpoint-path checkpoints/archivealpha_2350_v2_resume.pt --resume
```

Rulați din directorul `ai-engine`. Aceeași comandă reia checkpoint-ul după o
întrerupere. Pentru o rulare independentă folosiți alte căi de ieșire. Versiunea
v2 refuză checkpoint-uri vechi ori incompatibile cu datele, mapping-ul, splitul
sau parametrii de optimizare. Identitatea PGN este verificată prin cale, mărime
și timpul ultimei modificări; nu este un hash integral al datasetului.

Checkpoint-ul păstrează starea optimizatorului, generatorilor aleatori și scaler-ului
AMP. Fișierele sunt înlocuite atomic. Modelul cu cea mai mică pierdere pe validare
este `checkpoints/archivealpha_2350_v2_best.pth`; modelul final și checkpoint-ul de
reluare sunt distincte. Datele de 2350+ Elo nu certifică ratingul modelului.

Pozițiile sunt copiate fără istoricul mutărilor și stocate uint8, apoi convertite
în float32 numai la minibatch. Loader-ul sare peste movetext pentru jocurile din
celălalt split sau care nu trec filtrarea. Oprirea prefetch-ului închide producătorul
fără a parcurge restul arhivei. Partidele neterminate, cu erori PGN sau variante
nesuportate sunt excluse. Programul numără pozițiile eligibile înainte de prima
epocă pentru un program LR corect; `--total-steps` permite un orizont explicit.

CPU este configurația verificată local. `--device mps` selectează Apple Metal,
`--device cuda` selectează NVIDIA, iar `--device auto` alege acceleratorul disponibil.
Aceste variante necesită validare pe runtime-ul acceleratorului folosit; în Docker
pe Mac se utilizează CPU. `--threads` controlează PyTorch, iar `--prefetch` numărul
de chunk-uri pregătite în avans, nu numărul de procese de antrenare.

### Promovare ArchiveAlpha după fiecare epocă

După fiecare epocă, ArchiveAlpha evaluează modelul candidat al epocii curente
contra versiunii curente din `danibot.pth`, în **50 de partide**. Modelul `_best.pth`
rămâne o selecție separată după validare.
Fiecare model joacă 25 de partide cu fiecare culoare, cu deschideri pereche și
același buget MCTS: implicit 64 de simulări/mutare, maximum 400 de semimutări.
Doar **minimum 30 de victorii din 50** permite înlocuirea: remizele și partidele
oprite la limită nu contează ca victorii și nu reduc numitorul de 50.

La promovare se păstrează o copie `danibot.before_archive_<hash>.pth`, apoi
`danibot.pth` este înlocuit atomic. Dacă fișierul adversarului s-a modificat în
timpul evaluării, promovarea este refuzată. Rezultatul este scris lângă candidatul
evaluat în fișierul `.epoch-N.promotion.json`. Modelele deja încărcate de un backend în
execuție nu sunt reîncărcate de acest script; registrul de modele al aplicației
poate selecta separat un snapshot activ.

Comanda de 2350+ de mai sus include automat acest pas. Opțiuni:
`--champion-path danibot.pth --promotion-simulations 64 --promotion-max-plies 400`.
`--no-promotion-match` îl dezactivează pentru teste sau antrenări fără promovare.
Ieșirile de training/checkpoint trebuie să fie distincte de campion pentru a nu-l
suprascrie înainte de evaluare. Checkpoint-ul marchează epoca drept terminată
după evaluare. O evaluare întreruptă se reia de la ultimul checkpoint de training;
o rulare deja terminată nu repetă evaluările. Evaluarea păstrează starea aleatoare
a antrenării. Procesele deja pornite trebuie relansate cu aceeași comandă și
`--resume` pentru a încărca acest comportament.

### Stockfish: etichete policy + value și reluare

Precomputarea produce acum mutarea și evaluarea poziției din perspectiva celui
la mutare. Valoarea este `tanh(centipawns / 400)`, un target de distilare, nu o
probabilitate calibrată de victorie. Etichetele vechi FEN→mutare sunt acceptate;
pozițiile fără value nu primesc un target artificial de remiză.

```bash
./venv/bin/python precompute_stockfish.py --time-limit 0.1 --threads 4 --resume
./venv/bin/python stockfish_trainer.py --epochs 10 --device cpu --threads 4 \
  --batch-size 256 --val-fraction 0.1 \
  --model-path checkpoints/stockfish_candidate.pth
```

Precomputarea se salvează atomic la intervale și la întrerupere. `--resume`
completează etichetele vechi cu evaluări; analizele eșuate sunt reîncercate.
Trainerul necesită fișierul precomputat și nu mai apelează Stockfish în fiecare
epocă. Cache-ul de codări este limitat la 4096 poziții compacte.

Validarea grupează pozițiile cu aceleași patru câmpuri FEN într-un singur split,
indiferent de contoarele de mutări. Fișierul FEN nu conține identitatea partidei,
deci acest split nu garantează separarea pozițiilor înrudite din aceeași partidă.
Pe seturi foarte mici se poate folosi `--val-fraction 0` pentru teste tehnice.

Modelul final este salvat în calea specificată, cel mai bun pe validare în
`stockfish_candidate_best.pth`, iar starea de reluare în
`stockfish_candidate.resume.pt`. Repetați comanda de training cu `--resume`
pentru reluare de la ultima epocă terminată. Datasetul, mapping-ul și parametrii
relevanți sunt verificați; optimizatorul, scheduler-ul și ordinea batch-urilor sunt
restaurate. Acest trainer nu promovează automat modelul peste `danibot.pth`.

CSV validează acum parametrii CLI înaintea încărcării datelor, iar oprirea
prefetch-ului închide producătorul fără a citi restul arhivei. Formatele CSV și
checkpoint-urile existente rămân compatibile.

### ArchiveAlpha: pregătire CSV automată și resurse paralele

ArchiveAlpha pregătește automat `<pgn>.archive.csv` la prima rulare și îl reutilizează
la următoarele epoci/reluări. CSV-ul conține FEN, mutare, rezultat, GameId, Split și
indicii mutărilor legale; metadatele păstrează numărul de poziții pe partidă pentru
calculul exact al pașilor. Splitul, ordinea partidelor și câmpul en passant sunt
păstrate. Cache-ul se regenerează dacă se schimbă PGN-ul (cale/mărime/mtime), mapping-ul,
filtrul Elo, splitul sau legal-mask. Integritatea cache-ului este verificată prin
mărime/mtime, nu prin hash integral. `--prepared-csv PATH` schimbă destinația;
`--no-prepared-csv` păstrează citirea directă din PGN.

Pentru comanda existentă de 2350+, păstrați batch-size 256, chunk-size 100 și
ceilalți parametri ai checkpoint-ului. Resursele pot fi schimbate astfel:

```bash
--device mps --threads 4 --data-workers 2 --prefetch 2 \
--chunk-on-device --promotion-workers 8 --resume
```

`--data-workers` creează procese persistente de codare CSV (implicit 0, doar
thread-ul de prefetch). `--promotion-workers` distribuie cele 25 de perechi de
meciuri pe procese CPU, fiecare cu un singur fir PyTorch; implicit până la 8.
Rămân exact 50 de partide, 25 de fiecare culoare, aceeași deschidere pentru fiecare
pereche și pragul de 30 de victorii. Pentru comparații reproductibile, paralelizarea
folosește seed-uri pe pereche; rezultatele pot diferi de vechea secvență serială.

Chunk-on-device mută și măștile legale pe GPU și convertește intrările o singură
dată per chunk, evitând transferurile și sincronizările pentru fiecare minibatch.
Consumă mai multă memorie GPU; fără spațiu suficient, chunk-ul revine la transferuri
pe batch. Logurile sincronizează acceleratorul la limitele de măsurare, afișează
chunk-ul total după resume, progresul/ETA training, durata validării, durata totală
a epocii și progresul/ETA meciurilor. ETA training exclude validarea și meciurile.

Verificare locală, 9 decembrie 2026: subset de 100 partide, 7.801 poziții train,
batch 256 pe MPS: 1.093 poziții/s fără chunk-on-device și 2.790 cu acesta (timpul
buclei de antrenare, incluzând loader-ul, excluzând pregătirea inițială, validarea și
meciurile). Acestea nu garantează aceeași viteză pe arhiva completă. Benchmark-ul
sintetic separat `python benchmark_archivealpha_training.py --device mps --threads 4`
nu citește și nu modifică modelele utilizatorului.

Pentru o rulare NOUĂ, `--init-model danibot.pth` permite fine-tuning din campion,
cu căi noi de model/checkpoint. Opțiunea refuză un candidat sau checkpoint existent;
nu trebuie folosită la continuarea progresului curent. Datele mai rapide nu garantează
un Elo mai mare: promovarea rămâne bazată pe meciuri, iar modelul best pe validare
este salvat separat. Modelul activ nu este modificat de benchmark-uri.
