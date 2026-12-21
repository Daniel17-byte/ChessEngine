# MCTS în paralel

Rulează comenzile din `ai-engine`. Pentru extensia Rust folosește
`sh scripts/build_mcts_rust.sh` în mediul de dezvoltare cu Rust instalat.
Repornește procesul botului după recompilare.

## Lichess

- `--strategy mcts --ponder --ponder-workers 2` analizează simultan până la două
  răspunsuri ale adversarului. Valorile acceptate sunt 1–4, implicit 1.
  Toate variantele împart timpul din `--ponder-seconds`. Numai o variantă
  cu istoricul confirmat de server poate fi preluată în joc.
- `--mcts-workers 4` activează firele Rust pentru generarea mutărilor legale
  în loturi de cel puțin 16 poziții standard. Intervalul este 1–16, implicit 1.
  Selecția PUCT și actualizarea vizitelor rămân ordonate în fiecare arbore.
  `--threads` controlează separat firele PyTorch.
- Pentru ponder paralel și self-play cu inferență comună, o coadă grupează
  cererile pentru aceeași rețea și reține cel mult 2.048 de predicții brute.
  Cache-ul expiră la încheierea sesiunii de ponder sau a etapei de self-play.
  Vizitele, repetițiile și scorurile de căutare rămân separate.
  Dimensiunile diferite ale loturilor pot schimba evaluările numerice și
  uneori mutarea aleasă.

## Mirror Match

În `training/mirror_match/trainer.py`, opțiunea `--shared-inference mps --workers 2`
folosește două partide simultane cu aceeași copie a rețelei pe GPU, actualizată
la începutul fiecărei epoci. Sunt disponibile și `cpu` și `cuda`. Fără opțiune,
self-play păstrează procesele CPU. Fiecare partidă are propriul generator
aleator. Opțiunea se aplică numai generării partidelor.

## Comparații locale fără antrenare

```bash
./venv/bin/python -m evaluation.benchmarks.mcts_storage --device mps --workers 4 --positions 8 --simulations 12000
./venv/bin/python -m evaluation.benchmarks.mcts_parallel --device mps --workers 2 --positions 8 --simulations 12000
```

Primul test izolează costul generării mutărilor pe fire Rust. Al doilea
compară aceleași variante căutate succesiv și simultan pe o singură rețea.
Ambele alternează ordinea, exclud încălzirea și folosesc poziții fixe.
Debitul agregat se calculează pe toate variantele. Testele folosesc un număr
fix de simulări și nu estimează Elo sau rata de confirmare a predicțiilor.

## Extensii pentru căutarea în același arbore

Configurația Rust pentru MCTS folosește variabilele de mediu din exemplul următor.

```bash
export CHESS_RUST_TREE=1 CHESS_RUST_BOARD=1 CHESS_RUST_ROLLOUTS=1 CHESS_RUST_TT=1
```

- `CHESS_RUST_POLICY=1` este implicit cu extensia recompilată. Pentru pozițiile
  standard eligibile Rust păstrează mutările și probabilitățile în format compact,
  aplică softmax pe mutările legale și creează obiecte Python la cerere.
  `CHESS_RUST_POLICY=0` păstrează calculul anterior. Extensiile de promovare
  și Syzygy pot solicita în continuare o tablă Python.
- `--tree-workers 2` activează experimental execuția în paralel a ramurilor
  rezervate prin virtual loss. Un coordonator alege ramurile din același
  arbore și aplică rezultatele în ordine. De la 16 simulări cerute într-un lot,
  firele Rust joacă în paralel mutările și verifică pozițiile terminale.
  Intervalul este 1–8, implicit 1. Ordinea actualizărilor diferă când
  apar rezultate din cache sau poziții terminale.
- `--double-buffer` împarte loturile compacte de minimum 64 de poziții în două.
  CPU pregătește a doua jumătate după lansarea primei pe GPU. Se păstrează
  limita de simulări a lotului. Se folosește doar la inferență directă pe MPS
  sau CUDA, fără coada comună de ponder.
- `--tune-batches` activează și `--dynamic-batches`. Compară debitul măsurat
  pentru loturi în jur de 32, 64 și 128 de poziții. După minimum trei probe
  pentru fiecare dimensiune comparată, reduce lotul la un avantaj de peste
  10% și retestează periodic. Limitele de timp și simulări rămân prioritare.

Pentru comparații independente se pot folosi valorile `policy`, `parallel`,
`buffer`, `tuning` sau `all`. Exemplu pentru politica Rust:

```bash
./venv/bin/python -m evaluation.benchmarks.mcts_storage --device mps --compare policy --positions 8 --simulations 12000
```

Numărul de simulări este un plafon. Motorul se poate opri mai devreme când
rezultatul votului nu mai poate fi schimbat. Verifică și numărul de vizite,
mutările, statisticile rădăcinii și contoarele de utilizare înainte de a
compara debitul. Performanța depinde de hardware și de poziție.
