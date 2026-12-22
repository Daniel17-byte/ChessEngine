# MCTS în paralel

Rulează comenzile din `ai-engine`. Pentru extensia Rust folosește
`sh scripts/build_mcts_rust.sh` în mediul de dezvoltare cu Rust instalat.
Repornește procesul botului după recompilare.

## Cum verifici execuția MCTS în Rust

Cu extensia actualizată, `--strategy mcts` activează implicit noul control
al căutării. În jurnalul fiecărei mutări, `rust=driver+runner+review`
arată etapele folosite efectiv.

- `driver` coordonează rezolvarea exactă, alegerea rădăcinii, bugetul,
  verificările finale și avansarea arborelui.
- `runner` pregătește și rulează simulările cu istoricul poziției.
- `review` marchează intrarea în analiza iterativă a candidaților și a
  răspunsurilor adverse. Verifică separat adâncimea finalizată.

O soluție exactă poate încheia căutarea înainte de simulări. Cu timp puțin,
analiza finală poate lipsi. `rust=none` se referă doar la aceste trei etape.
Python păstrează integrarea cu Lichess, obiectele python-chess, adaptoare
pentru ceas și verificări tactice, coada comună și inferența PyTorch/MPS.
CoreML poate evalua direct din Rust inclusiv în analiza tactică din modul
mixt. Chess960 și funcțiile de evaluare personalizate pot folosi căile
compatibile.

Pentru comparație, `CHESS_RUST_DRIVER=0` restabilește coordonarea anterioară
cu traversarea nativă disponibilă. `CHESS_RUST_MCTS=0` dezactivează extensia
MCTS. Setează variabilele înainte de pornire.

Pe Mac cu exportul CoreML local și MPS disponibil, rulează din `ai-engine`

```sh
CHESS_TEST_COREML=1 ./venv/bin/python -m pytest -q tests/test_coreml_native.py
./venv/bin/python -m evaluation.benchmarks.mcts_driver --rounds 3 --simulations 256
```

Benchmarkul alternează ordinea versiunilor, golește arborele și cache-ul
și exclude încălzirea. Compară mutarea, vizitele și valorile cumulate ale
copiilor rădăcinii pe trei poziții. Separat, verifică analiza tactică pe
două poziții cu 384 de simulări și o limită de trei secunde. Aceste măsurători
nu estimează Elo.

## Lichess

Pentru două partide rapid în același proces, din `ai-engine`, pornește

```sh
./venv/bin/python integrations/lichess/lichess_bot.py \
  --strategy mcts --inference-backend mixed --simulations 30000 --depth 7 \
  --threads 12 --tree-workers 4 --mcts-workers 2 --opening auto --book-moves 20 \
  --ponder --ponder-seconds 10 --clock 10+0 --max-games 2 --auto-challenge --allow-rated
```

Comanda trimite provocări rated de 600 de secunde fără increment și selectează
adversarii după ratingul rapid. Pentru Classical folosește `--clock 30+0`
sau `--clock 30+20`. Ambele selectează adversarii după ratingul Classical.
Provocările primite pot avea orice cadență.
`--max-games` este implicit 1 și limitează partidele noi. La reconectare,
botul urmărește toate partidele începute, inclusiv cele peste limita curentă.

În MCTS, arborii și istoricul rămân separate. Când mai multe partide sunt
active, coada de inferență grupează pozițiile și păstrează până la 4.096
de predicții brute ale rețelei principale. Analiza tactică Mixed păstrează
CoreML separat. Urgențele de timp au prioritate, apoi pozițiile tactice.
Ponder pornește numai când nicio partidă nu cere o mutare și este oprit
când începe o căutare de joc.

La începutul mutării, botul împarte `--tree-workers` la numărul de partide
active, cu minimum un worker per arbore. Dacă există căutări concurente,
reduce plafonul simulărilor pentru noua căutare în funcție de prioritate.
Căutările deja începute își păstrează bugetul. `--threads` rămâne setarea
globală PyTorch. Jurnalul afișează `active`, `searching`, `priority`, `sims`
și `tree_workers` pentru mutări.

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

Cu extensia recompilată, motorul activează automat pentru șah standard arborele,
tabla, simulările, memoria de predicții și controlul MCTS în Rust. Valorile
implicite sunt echivalente cu următoarele setări.

```bash
export CHESS_RUST_TREE=1 CHESS_RUST_BOARD=1 CHESS_RUST_ROLLOUTS=1 CHESS_RUST_TT=1
export CHESS_RUST_CONTROL=1 CHESS_RUST_TACTICS=1
```

- Controlul Rust gestionează bugetul de simulări, loturile, explorarea la
  rădăcină, acoperirea răspunsurilor adversarului și oprirea la timp.
  `control=Rust` în jurnalul Lichess indică configurația de pornire.
  `mcts.last_native_control` arată ce a folosit ultima căutare.
- La șah standard, strategiile `mcts` și `model` folosesc codificarea în
  18 planuri din Rust. Evaluarea nativă include structura pionilor,
  mobilitatea, presiunea asupra regelui și analiza capturilor. Inferența
  poate folosi direct CoreML din Rust sau adaptorul Python. Rust consultă direct tabelele Syzygy.
- Variantele și extensiile vechi folosesc implementările compatibile.
  Pentru comparații, `CHESS_RUST_CONTROL=0` dezactivează controlul
  nativ al simulărilor și etapele care depind de el. `CHESS_RUST_TACTICS=0` dezactivează
  funcțiile tactice din adaptorul de evaluare. Repornește procesul după schimbări.
- Pentru comparația controlului rulează
  `./venv/bin/python -m evaluation.benchmarks.mcts_storage --compare control --device mps --positions 12 --simulations 12000`.
  Verifică și statisticile fiecărei mutări la rădăcină. Repetă testul pe
  același dispozitiv, fără procese concurente care folosesc GPU-ul.

- `CHESS_RUST_POLICY=1` este implicit cu extensia recompilată. Pentru pozițiile
  standard eligibile Rust păstrează mutările și probabilitățile în format compact,
  aplică softmax pe mutările legale și creează obiecte Python la cerere.
  `CHESS_RUST_POLICY=0` păstrează calculul anterior. În format compact,
  Rust estimează și cele patru promovări lipsă de pe d7 pe e8. Indicii
  antrenați și greutățile rețelei rămân neschimbate.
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

## Arena Rust, PUCT și precizia pe Apple Silicon

Rulează `sh scripts/build_mcts_rust.sh` după actualizarea surselor Rust și
repornește procesul. Scriptul selectează interfața de buffer pentru Python
3.11+ și compatibilitatea cu Python 3.10 dacă acesta este interpretul local.

- `CHESS_ZERO_COPY=1` este implicit. Rust citește direct memoria CPU a
  scorurilor FP32 contigue. Dacă datele sunt necontigue sau extensia folosește
  Python 3.10, se păstrează conversia în bytes. Transferul de pe GPU rămâne.
- `--rust-arena` activează stocarea nodurilor în blocuri de vecini și selecția
  PUCT în Rust fără GIL. Mutările nevizitate ocupă și ele loc în arenă. La
  schimbarea rădăcinii, arborii de minimum 32.768 de intrări păstrează doar
  subarborele util. Opțiunea este experimentală.
- Cu `--rust-arena --tree-workers 2` firele pot selecta simultan continuări
  pe ramuri distincte. Când există mutări obligatorii sau cote de explorare
  pentru adversar, coordonatorul păstrează ordinea lor. Se pot schimba
  distribuțiile de vizite în comparație cu căutarea pe un fir.
- `--incremental-encoding` actualizează diferențele dintre măștile pozițiilor
  consecutive din același lot, separat pentru alb și negru. Nu păstrează
  stare între partide. Începe cu această opțiune dezactivată.
- `--inference-backend mps-fp16` selectează precizia redusă pe GPU-ul Mac.
  Pentru referința FP32 folosește `--inference-backend mps`. Benchmarkul
  face o copie a rețelei înainte de conversie. Greutățile salvate rămân intacte.

Comparații din directorul `ai-engine` cu un set reproductibil de poziții

```bash
for mode in zero-copy delta arena puct fp16; do
  ./venv/bin/python -m evaluation.benchmarks.mcts_storage \
    --device mps --positions 8 --simulations 12000 --compare "$mode"
done
```

`arena` compară stocarea anterioară cu arena pe un fir. `puct` compară un fir
cu două în arenă. `fp16` raportează separat mutările alese după simulări,
prima mutare legală din politica rețelei și abaterea evaluării la rădăcină.
Aceste teste măsoară căutarea MCTS, fără carte de deschideri, verificările
tactice finale, latența rețelei sau managementul timpului din partide.

## Alpha-Beta și verificarea mutării finale

Pentru șah standard, extensia Rust ordonează candidații după schimburile de
material, mutarea preferată, mutările care au produs tăieri și istoricul lor.
Verifică și condițiile de siguranță pentru null move. Python furnizează
candidații rețelei, evaluările și accesul de rezervă la Syzygy. Setarea
`CHESS_RUST_ALPHA=0` selectează recursia de referință.

Fiecare căutare Alpha-Beta are două cache-uri Rust reutilizate între iterații.
Tabela de transpoziții păstrează până la 32.768 de scoruri și limite.
Cache-ul de ordonare păstrează până la 8.192 de liste de mutări. Cheia
include poziția, contorul de semimutări, distanța de la rădăcină și mutările
reversibile din căutare. Scorurile sondărilor și ale extensiilor au chei separate.
Folosește câte un obiect `Search` pentru fiecare rădăcină și istoric de partidă.

Tabla Python este actualizată înainte de apelurile pentru candidați, evaluare
și consultarea tabelelor prin Python. Contoarele Rust sunt adăugate la `search.stats` la ieșirea din
căutare, inclusiv la întrerupere. `search.table` expune diagnosticul rădăcinii
pentru căutarea nativă. `search._native_table.sizes()` raportează numărul
de scoruri și de liste de mutări când extensia este disponibilă.
`search.table.clear()` și `search.order_cache.clear()` golesc separat
cache-urile corespunzătoare între căutări.

Înaintea mutării, motorul verifică matul imediat, patul, repetările și
posibilitatea adversarului de a cere remiza. Când există o soluție Syzygy
pentru evitarea patului, aceasta are prioritate. Setarea
`CHESS_RUST_TACTICS=0` dezactivează verificările Rust din adaptorul tactic.

Compară separat căutarea cu evaluator simplu și rularea cu inferență pe CPU.
Ambele teste verifică acordul dintre decizii și folosesc poziții fixe.

```bash
./venv/bin/python -m evaluation.benchmarks.rust_alpha --positions 128 --rounds 3
CHESS_INFERENCE_DEVICE=cpu ./venv/bin/python -m evaluation.benchmarks.rust_alpha \
  --model --positions 8 --depth 3 --width 3 --rounds 2
```

### Verificarea tactică a mutării finale

În șah standard, extensia Rust verifică sacrificiile de damă, răspunsurile
forțate și furcile prin șah. Pentru a confirma un sacrificiu, fiecare apărare
legală trebuie să permită o continuare de mat. Căutarea pe șahuri permite
o primă mutare liniștită când au rămas cel mult zece piese. Epuizarea timpului
nu confirmă matul. Căutarea completă de mat rămâne disponibilă separat.

Pentru a compara selecția tactică veche și cea nativă, rulează din `ai-engine`

```bash
./venv/bin/python -m evaluation.benchmarks.rust_finish --positions 1000 --rounds 3
```

Testul folosește poziții de mijloc și ordonează aleatoriu mutările legale
cu o sămânță fixă. Ambele versiuni primesc aceeași ordine. Se raportează
mediana timpului pe rundă, numărul total de alegeri schimbate și pozițiile
la care versiunile au decis diferit. Măsurarea exclude inferența și căutarea
MCTS. Nu estimează Elo.

## Syzygy în Rust

Buildul implicit folosește `shakmaty` și `shakmaty-syzygy` (GPL-3.0-or-later).
Versiunile fixate în Cargo.lock necesită Rust 1.97 sau mai recent. Pentru
un build fără aceste biblioteci, folosește opțiunile Cargo
`--no-default-features --features buffer` pe Python 3.11+ sau
`--no-default-features --features legacy` pe Python 3.10.

Motorul indexează `resources/syzygy` și directoarele din `SYZYGY_PATH`.
Fișierele sunt deschise la cerere. Pentru șah standard fără drepturi de rocadă,
Rust consultă tabelele la rădăcină și în MCTS și Alpha-Beta până la șapte piese.
Disponibilitatea depinde de material și de fișierele locale. WDL indică
rezultatul după resetarea contorului. DTZ ajută la verificarea limitei de
50 de mutări. Cu acoperire incompletă, motorul acceptă direct o mutare
din tabele numai dacă victoria este demonstrată. La o citire nerezolvată,
încearcă și python-chess, apoi continuă căutarea dacă rezultatul rămâne necunoscut.

Setarea `CHESS_RUST_SYZYGY=0` înainte de pornire selectează python-chess.
Compară implementările pe poziții de 3–5 piese cu fișierele locale deja
accesate, separat de inferență și de simulările MCTS.

```bash
./venv/bin/python -m evaluation.benchmarks.rust_syzygy --positions 1000 --rounds 2
```

## Selecția candidaților și analiza tactică

Pentru scoruri float32 în șah standard, Rust generează mutările legale și
calculează clasamentul o singură dată pe poziție în cadrul căutării. Dacă
scorurile legale sunt egale sau nefinite, motorul folosește selecția originală
din PyTorch sau NumPy pentru a păstra comportamentul dependent de dispozitiv.

Verificarea MCTS stabilește câte mutări analizează în funcție de ceas,
presiunea asupra regelui, sacrificii și faza partidei. Păstrează capturile
profitabile, furcile confirmate, amenințările directe de mat și pionii liberi
avansați chiar dacă depășesc limita. Pentru pozițiile cu cel puțin 14
semimutări fără captură sau mutare de pion, analiza atacurilor păstrează
implementarea care verifică istoricul complet al repetițiilor.

Comanda următoare compară ordinea mutărilor legale, topul modelului și
listele tactice folosind aceleași predicții. Timpii exclud inferența și
simulările MCTS. Testul verifică echivalența deciziilor și timpul celor
două etape, fără să estimeze Elo.

```bash
CHESS_INFERENCE_DEVICE=cpu ./venv/bin/python -m evaluation.benchmarks.rust_policy   --positions 1000 --rounds 3 --top-n 5 --review
```

## Timpul de gândire și contrajocul

Extensia include deciziile de timp din `rust/mcts/src/clock.rs`. Pentru
Lichess, Python citește ceasurile și incrementul în milisecunde. Rust
calculează bugetele în secunde, adâncimea și limita de simulări. Python
păstrează momentul de start, gestionează evenimentele și trimite mutarea.
Un joc fără ceas nu primește o limită artificială.

După ieșirea din carte, bonusul pentru primele cinci mutări și căutările
intensive de la mijlocul jocului păstrează condițiile de timp existente.
La nivel local, Rust calculează și timpul rezervat verificării MCTS,
adâncimea căutării de mat și numărul de răspunsuri analizate.
Pentru comparații, setează `CHESS_RUST_CLOCK=0` înainte de pornire.

În analiza defensivă, Rust verifică schimburile de material și caută
răspunsuri care amenință regele după o captură. Dacă timpul expiră în timpul
analizei schimburilor, sunt păstrate doar scorurile finalizate. Un răspuns
neverificat din lipsă de timp apare în statistici ca `incomplete`.

Din directorul `ai-engine`, comenzile de verificare sunt

```bash
./venv/bin/python -m pytest -q tests/test_clock_search.py tests/test_rust_clock.py
./venv/bin/python -m evaluation.benchmarks.rust_defense --positions 1000 --rounds 3
```

Benchmarkul compară primele opt mutări legale și capturile profitabile
suplimentare pentru analiza schimburilor, apoi fiecare captură legală pentru
contrajoc. Raportează mediana pe rundă. Timpii exclud inferența, simulările
MCTS și comunicarea cu Lichess.

## Inferență CoreML pe macOS

Cu Python 3.11+ și extensia Rust recompilată, backendul `coreml` și partea
CoreML din `mixed` folosesc implicit exportul existent `network.mlpackage`
prin API-ul Apple. Rust împarte intrările în loturi de maximum 128 și
eliberează GIL în timpul predicției. Alegerea automată a backendului rămâne
neschimbată. În modul `mixed`, căutarea principală folosește în continuare MPS.

Pentru comparație, pornește procesul cu `CHESS_RUST_COREML=0`. Această cale
folosește `coremltools`, la fel ca în cazul unei extensii vechi sau al unei
erori la încărcarea nativă. Generarea unui export nou necesită `coremltools`.

Verifică ambele ieșiri ale modelului Miguel V2 cu exportul local existent.

```sh
CHESS_TEST_COREML=1 venv/bin/python -m pytest -q tests/test_coreml_native.py
```

## Loturi directe între arbore și model

Cu extensia recompilată, `CHESS_DIRECT_BATCHES=1` este implicit. Pentru
arborele, memoria de predicții și politica native, Rust păstrează cheile
pozițiilor, elimină duplicatele în ordinea selecției și trimite către Python
doar intrarea codificată pentru inferență. Predicțiile sunt asociate din nou
cu nodurile în Rust. Se păstrează procesarea în paralel a mutărilor legale.

Loturile care cer o tablă Python pentru finaluri sau extensii ale politicii
folosesc calea anterioară. Aceeași cale rămâne activă cu o coadă de inferență
partajată sau cu două buffere. Pentru comparație setează
`CHESS_DIRECT_BATCHES=0` înainte de pornire.

### Predicții CoreML directe în arbore

Pe macOS, cu `--strategy mcts --inference-backend coreml` și extensia
recompilată, loturile directe compatibile trec din Rust la CoreML și înapoi
în arbore fără apelul Python pentru predicție. Codificarea standard și cea
incrementală folosesc aceleași funcții ca ruta intermediată de Python.

Pentru comparație setează `CHESS_DIRECT_COREML=0`. Această opțiune păstrează
backendul CoreML și dezactivează doar legătura directă cu arborele. Modelul
cu hook-uri locale de tip forward, loturile speciale și cozile partajate
păstrează ruta anterioară. Selecția `auto` rămâne independentă. În modul
`mixed` căutarea principală folosește MPS, deci această optimizare nu se aplică.

### Reutilizarea memoriei și codificarea în paralel

La inferența directă CoreML, Rust reutilizează memoria pentru intrări și
cele două ieșiri pe durata căutării. Sesiunea Apple păstrează cel mult două
dimensiuni de intrare și furnizorii lor de date.

`CHESS_COREML_CHUNK=128` este valoarea implicită. Când rămân peste 128 de
poziții distincte de evaluat într-un lot, un fir Rust pregătește următoarea
parte în timp ce CoreML procesează partea curentă. Arborele primește toate
rezultatele înaintea selecției următoare. Contorul `last_coreml_overlaps`
indică numărul de porțiuni trimise în avans în ultima căutare.

- `CHESS_COREML_CHUNK=0` păstrează reutilizarea memoriei și procesează
  secvențial porțiuni de maximum 128 de poziții.
- Valorile 1–128 stabilesc dimensiunea porțiunilor. Valorile mici pot crește
  numărul de apeluri CoreML și pot schimba rotunjirile numerice.
- La dimensiunea implicită de 32 a lotului MCTS sau cu loturi dinamice de
  maximum 128, setarea implicită evită pornirea firului. Pentru a testa
  suprapunerea la 128 folosește un lot fix `--mcts-batch-size 256` fără
  `--dynamic-batches` sau `--double-buffer`. Dimensiunea lotului MCTS poate
  schimba selecția mutărilor. Compară modurile la aceeași dimensiune.

## Verificarea deciziilor tactice

În căutarea competitivă, motorul păstrează în analiză mutarea cu cea mai
mare probabilitate la rădăcină. Când propunerea finală diferă de liderul
după vizite sau de prima alegere a rețelei, verificarea Rust compară
continuările la 4, 6 și 8 semimutări după candidat. Prima replică include
toate mutările legale. Urmează capturi, șahuri, răspunsuri la șah și
amenințări de promovare. Se folosește doar ultima iterație completă.
Verificarea respectă termenul căutării, cu cel mult 120 ms pentru comparație.
Deciziile de mat, conversie și protecție au prioritate.

În jurnal, `overrides` arată etapele care au schimbat mutarea în format UCI.
`leader` și `policy_top` identifică votul MCTS și priorul maxim.
`forcing_cp` este bilanțul material al variantelor după verificare, din
perspectiva jucătorului la mutare. Nu reprezintă o evaluare Stockfish.

Pentru regresie, din `ai-engine` cu Stockfish instalat local, rulează

```sh
./venv/bin/python -m evaluation.benchmarks.mcts_conflicts --backend mixed
```

Setul fix conține șapte poziții cu istoric complet. `--recent 20` adaugă
până la 20 de greșeli distincte din analizele locale ale partidelor încheiate.
Implicit se folosesc 5 secunde pe poziție, maximum 12.000 de simulări și
adâncimea 6 pentru căutarea matului. Fără `--backend mixed` se folosește
Torch. Nu se folosește cartea de deschideri sau analiza pe timpul adversarului.

Stockfish la adâncimea 18 compară strict mutarea din partidă, alternativa
arhivată și decizia curentă. Pierderea este diferența față de cea mai bună
dintre acestea, în centipioni. Scorurile de mat sunt codificate cu 10.000.
Rezultatele ajung în `outputs/analysis/mcts_conflicts.json`. La repetare,
fișierul precedent se păstrează cu sufixul `.previous.json`. Pentru aceleași
setări, `improvement_cp` pozitiv înseamnă o pierdere mai mică.
