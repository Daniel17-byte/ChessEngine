# Chess AI Engine

Rulează comenzile din directorul `ai-engine`. Pentru lista opțiunilor adaugă `--help` după orice comandă.

```bash
./venv/bin/python main.py --help
./venv/bin/python main.py serve
./venv/bin/python main.py lichess --model miguelV2_best.pth --help
./venv/bin/python main.py evaluate elo --model miguelV2_best.pth --strategy model
./venv/bin/python main.py evaluate cutechess --dry-run
./venv/bin/python main.py benchmark search
./venv/bin/python main.py dataset filter-elo --help
./venv/bin/python main.py dataset pgn-to-csv --help
./venv/bin/python main.py train archive-alpha --help
./venv/bin/python main.py train mirror-match --help
./venv/bin/python main.py train csv --help
```

Poți apela și modulele direct prin `./venv/bin/python -m evaluation.elo.estimate_elo --help`.
În comenzile de antrenare precizează calea completă sau relativă la `ai-engine` pentru greutăți.
Pentru reluare, indică fișierele existente din `models/checkpoints/` și verifică locația datelor folosite inițial.

| Director | Conținut |
| --- | --- |
| `api/`, `runtime/` | Flask, WebSocket, autentificare și procese de fundal |
| `core/`, `search/`, `fastgame/` | Joc, căutare, deschideri, finaluri și extensii Cython |
| `config/` | Căi comune în `paths.py`, Gunicorn și lista adversarilor |
| `datasets/` | Scripturi de filtrare, generare, pregătire, etichetare și validare |
| `data/` | Fișiere brute, procesate, etichetate, puzzle-uri, selfplay și LC0 |
| `training/` | Archive Alpha, Mirror Match, antrenare supervizată, reinforcement și funcții comune |
| `models/` | ChessNet, registru, modele de producție, experimentale, externe și checkpoint-uri |
| `evaluation/` | Elo, turnee, puzzle-uri și benchmark-uri |
| `integrations/`, `engines/` | Adaptoare Lichess, UCI și Stockfish, respectiv programe externe locale |
| `resources/` | Maparea mutărilor, cărți de deschidere și tabele Syzygy |
| `outputs/` | Rulări, loguri, rapoarte, rezultate Elo și turnee |
| `secrets/` | Token-uri locale excluse din Git și din imaginea Docker |
| `scripts/`, `tests/`, `docs/` | Utilitare, teste și ghiduri |

## Date și Docker

Pune modelele locale în `models/production/` înainte de a construi imaginea.
Docker folosește volumele Compose existente prin `CHESS_OUTPUT_ROOT` și `CHESS_PUZZLES_DIR`.
Pe gazdă, legăturile locale `training-data -> data/puzzles` și `.admin-token -> secrets/.admin-token`
păstrează compatibilitatea cu Compose. Pe o instalare nouă recreează aceste legături după configurarea datelor și a secretului.
Token-ul Lichess se citește din `secrets/token_lichess.txt`.

Vezi [exemplele de comenzi](docs/commands.txt), [antrenarea CSV](docs/CSV_TRAINING_README.md),
[ghidul de antrenare](docs/TRAINING_ENGINE_README.md) și [Cython](docs/README_CYTHON_GAME.md).

## Cute Chess: Miguel policy-only evaluation

From `ai-engine`, run:

```sh
./venv/bin/python main.py evaluate cutechess
```

Defaults: Miguel V2, **top_n=1 / depth=1**, no MCTS, 50 games against each
Stockfish UCI Elo target (1600, 1800, 2000, 2200), 120+1 time control and four
concurrent games. Each engine uses one CPU thread; model inference is forced to
CPU. The included 12-opening suite is played in color-reversed pairs. Supply a
larger PGN suite with `--openings` for a broader evaluation.

Results go to a new `outputs/tournaments/cutechess/<timestamp>/` folder: PGNs, logs, exact command
arguments and `summary.json`. Capped, crashed, timed-out or otherwise nonterminal
positions are excluded from the strength estimate, even if Cute Chess assigns a
result. Consult the excluded count: many exclusions make the estimate unreliable.
The reported strength is relative to Stockfish's UCI Elo targets under the chosen
conditions, not a measured Lichess/FIDE rating. No rated online games are played.

```sh
./venv/bin/python main.py evaluate cutechess --elos 1800 2000 2200 --games 100 --concurrency 4
./venv/bin/python main.py evaluate cutechess --dry-run
```

Local CLI: `engines/cutechess/cutechess-cli`, compiled from the official Cute Chess
v1.5.1 source (commit 45e923949e43570886c0ad3392f514e743839c6b) with the installed
Homebrew Qt. It depends on that Qt installation. Use `--cutechess /path/to/cli`
on another machine. The binary and results are excluded from Git/Docker.
The UCI adapter is `integrations/uci/miguel_uci.py`; its stdout is reserved for UCI messages.

## Rust pentru MCTS

Modulul din `rust/mcts` generează mutările legale în loturi și verifică dacă
există mutări la frunzele arborelui. Bucla Rust selectează ramurile, grupează
pozițiile pentru inferență și coordonează actualizarea arborelui. Cu tabla Python, reține până la
512 poziții per căutare, separat pe ramuri, până la adâncimea de 12 semimutări.
Căutarea poate continua mai adânc. Modulul este comun partidelor locale, botului
Lichess și generării de exemple prin self-play în Mirror Match. PyTorch face
inferența și antrenarea. Arborele PUCT folosește în continuare extensia Cython
când aceasta este disponibilă. Chess960 păstrează traseul Python.

Pe macOS sau Linux, cu Rust și Cargo instalate, rulează comenzile următoare din `ai-engine`.

```bash
sh scripts/build_mcts_rust.sh
./venv/bin/python -m pytest -q tests/test_rust_mcts.py
./venv/bin/python -m evaluation.benchmarks.rust_mcts --rounds 6 --simulations 256 --threads 2
```

Extensia se încarcă automat la pornirea procesului. Dacă lipsește, motorul
folosește python-chess. Pentru o rulare fără Rust setează `CHESS_RUST_MCTS=0`.
Bucla Python rămâne implicită. Activează bucla experimentală Rust cu
`CHESS_RUST_ROLLOUTS=1` înainte de pornire. Adaugă `--rollouts-only` la benchmark pentru a izola efectul buclei.
Cu `--warm-cache` măsori separat căutarea cu predicțiile deja disponibile.
Benchmarkul necesită extensia și modelul local implicit. Rulează implicit pe CPU. Alternează
cele două variante, golește cache-ul între poziții și compară vizitele și
valorile de la rădăcină cu același număr de simulări și aceeași inițializare
aleatoare. Măsoară bucla MCTS cu inferență, fără antrenare, carte de
deschideri, verificarea tactică finală sau trafic Lichess.

### Experimente MCTS pe Apple Silicon

Cu `CHESS_RUST_TREE=1` nodurile, selecția PUCT, vizitele virtuale și propagarea
valorilor folosesc Rust. Variabila se poate combina cu `CHESS_RUST_ROLLOUTS=1`.
Cu `CHESS_MPS_OVERLAP=1` motorul generează mutările legale în timp ce așteaptă
predicțiile GPU. Toate trei sunt opționale. Recompilează extensia și repornește
procesul înainte de prima utilizare.

În ordine, comenzile măsoară etapele inferenței, compară programarea lucrului pe
GPU, apoi compară arborele și bucla Rust cu implementarea curentă. Pentru ultima
comparație, ambele variante generează mutările legale în Rust.

```bash
./venv/bin/python -m evaluation.benchmarks.rust_mcts --device mps --threads 8 --profile --rounds 30
./venv/bin/python -m evaluation.benchmarks.rust_mcts --device mps --threads 8 --overlap-only --simulations 512 --rounds 6
./venv/bin/python -m evaluation.benchmarks.rust_mcts --device mps --threads 8 --rollouts-only --tree --simulations 512 --rounds 6
```

### Loturi adaptive pentru MCTS

Pentru botul Lichess folosește `--strategy mcts --dynamic-batches`. Limita
implicită în acest mod este 128. Dacă ai deja `--mcts-batch-size 32` în
comandă, elimină opțiunea sau schimbă valoarea la 128. Fără modul adaptiv,
dimensiunea implicită rămâne 32.

Căutarea pornește cu loturi mici și crește până la 128 când ramurile permit
evaluări distincte. La schimbarea liderului sau când scorurile sunt apropiate,
limita scade la 64. Ultimele loturi țin cont de timpul măsurat. În loguri,
`avg_visits` și `max_visits` includ vizitele rezolvate din cache.

Pentru comparația locală folosește un CSV cu coloanele `fen` și `stockfish`
(mutarea în UCI). Implicit se citește `outputs/benchmarks/miguel_agreement_games/stockfish.csv`.
Poți indica alt fișier prin `--reference`. Testul compară liderii după vizite,
înainte de verificarea tactică finală. Durata include inițializarea rădăcinii.

```bash
./venv/bin/python -m evaluation.benchmarks.mcts_batches --device mps --positions 32 --simulations 2048
./venv/bin/python -m evaluation.benchmarks.mcts_batches --device mps --positions 40 --simulations 12000 --seconds 0.35 --seed 907
```

### Tabela de transpoziții și alocarea nodurilor

Setează `CHESS_RUST_TT=1` pentru tabela Rust de predicții. Fiecare motor
are o tabelă proprie, inclusiv în timpul ponderării. Cheia conține piesele,
culorile, partea la mutare, drepturile de rocadă și câmpul en passant. Istoricul
repetițiilor și rezultatele Syzygy se verifică separat. La capacitate se elimină
câte o poziție veche, în ordinea inserării. După umplere, conținutul poate
diferi de varianta Python care elimină un sfert dintre poziții simultan.

Cu `CHESS_RUST_TREE=1`, ramurile neexplorate păstrează doar mutarea și
probabilitatea. Nodul complet apare la selecție sau la citirea listei de copii.
Combină cu `CHESS_RUST_ROLLOUTS=1` pentru a evita materializarea listei
în timpul coborârii prin arbore.

După recompilare, compară cele două variante cu loturi adaptive identice.
Adaugă `--tt-only` pentru a folosi arborele Rust în ambele variante.
Numărul de noduri complete este măsurat după colectarea obiectelor nefolosite
și nu reprezintă memoria totală a procesului.

```bash
sh scripts/build_mcts_rust.sh
./venv/bin/python -m evaluation.benchmarks.mcts_storage --device mps --positions 16 --simulations 2048
./venv/bin/python -m evaluation.benchmarks.mcts_storage --device mps --positions 6 --simulations 12000
```

### Tabla Rust în simulări

Activează `CHESS_RUST_ROLLOUTS=1` și `CHESS_RUST_BOARD=1` după recompilare.
Rust preia istoricul reversibil, păstrează calea curentă și revine la ultimul
nod comun între două simulări. Pentru inferență și Syzygy construiește o
poziție Python fără stiva de mutări. Evaluatorii personalizați, pozițiile
incompatibile și instalările fără codificatorul Cython folosesc tabla Python.

În simulările competitive cu `draw_on_threefold`, remiza se evaluează la
a treia apariție sau după 100 de semimutări fără captură ori mutare de pion,
conform pragului Lichess. În simulările fără revendicarea remizei pragurile
automate sunt cinci apariții și 150 de semimutări. Matul are prioritate.

```bash
./venv/bin/python -m evaluation.benchmarks.mcts_storage --board-only --device mps --positions 6 --simulations 12000
```

### Codificarea nativă a pozițiilor MCTS

Cu tabla și simulările Rust active, extensia actualizată codifică direct cele
18 planuri float32 ale pozițiilor selectate. Cu arborele Rust activ folosește
apeluri directe pentru selecție, vizite virtuale și actualizarea nodurilor.
Cu tabela Rust activă verifică predicțiile în Rust. Syzygy și extensiile
politicii pentru mutări lipsă păstrează accesul la poziția Python completă
fără stivă. PyTorch execută în continuare rețeaua.

După recompilare, comenzile existente cu `CHESS_RUST_ROLLOUTS=1` și
`CHESS_RUST_BOARD=1` activează automat optimizarea. Pentru comparație poți
seta `CHESS_RUST_PIPELINE=0`. Benchmarkul de mai jos păstrează aceleași
setări ale arborelui, tablei, cache-ului și loturilor în ambele variante.

```bash
./venv/bin/python -m evaluation.benchmarks.mcts_storage --pipeline-only --device mps --positions 8 --simulations 12000
```

### Verificări tactice Rust

Extensia actualizată activează implicit pentru șah standard evaluarea schimburilor
(SEE), ordonarea mutărilor pentru alpha-beta, căutarea de capturi și evadări din
șah (quiescence), analiza furcilor și a motivelor tactice și căutarea iterativă
de mat. Selecția neuronală și verificarea
liniilor de șah forțat rămân în Python. Pentru iterațiile de mat care pot
ajunge la sondarea Syzygy se păstrează implementarea existentă. Chess960 și
pozițiile neacceptate de extensie folosesc implementarea Python/Cython.

La pornirea botului, `Tactical search=Rust` confirmă disponibilitatea extensiei.
Setează `CHESS_RUST_TACTICS=0` pentru implementarea de referință.
Dezactivarea extensiei prin `CHESS_RUST_MCTS=0` sau `CHESS_NATIVE_SEARCH=0`
dezactivează și aceste verificări native.

```bash
sh scripts/build_mcts_rust.sh
./venv/bin/python -m pytest -q tests/test_rust_tactics.py
./venv/bin/python -m evaluation.benchmarks.rust_tactics --positions 1000 --rounds 3
```

Benchmarkul compară rezultatele operațiilor tactice pe aceleași poziții și
afișează timpul median pe întregul eșantion. Testul de mat folosește trei
semimutări. Nu include inferența rețelei sau conexiunea Lichess.

### Alpha-beta în Rust

Pentru șah standard, extensia compilată activează implicit recursia alpha-beta
în Rust. Include ferestrele PVS, reducerile pentru mutări târzii, extensiile
de șah și verificarea tăierilor după mutarea nulă. Python furnizează lista de
candidați, evaluarea neuronală, Syzygy și ordonarea pe baza istoricului.
Strategia model și analiza finală MCTS folosesc aceeași recursie. Chess960,
pozițiile incompatibile și versiunile vechi ale extensiei folosesc Python.

Poți reveni la recursia Python cu `CHESS_RUST_ALPHA=0`, păstrând verificările
tactice Rust. La pornirea botului vezi `alpha-beta=Rust` sau `alpha-beta=Python`.

Prima comparație măsoară căutarea cu evaluator material și candidați determinați
de ordinea mutărilor legale. A doua include predicțiile modelului pe GPU-ul Mac.
Ambele folosesc aceeași configurație a verificărilor tactice pentru ambele variante.

```bash
sh scripts/build_mcts_rust.sh
./venv/bin/python -m evaluation.benchmarks.rust_alpha --positions 1000 --depth 5 --width 3 --rounds 3
CHESS_INFERENCE_DEVICE=mps ./venv/bin/python -m evaluation.benchmarks.rust_alpha --model --positions 12 --depth 4 --width 3 --rounds 2
```
