# Comparația A/B a căutării

Rulează din ai-engine. Pentru comparația rapidă pe cele 500 de poziții folosește

```bash
CHESS_INFERENCE_DEVICE=cpu venv/bin/python -m evaluation.benchmarks.run_suite \
  --depth 5 --seconds 0.6 --judge-depth 12 --workers 4 --threads 1 \
  --output outputs/suite_fast.jsonl
```

Pentru a izola Null Move Pruning la adâncime mai mare folosește

```bash
CHESS_INFERENCE_DEVICE=cpu venv/bin/python -m evaluation.benchmarks.run_suite \
  --feature NULL_MOVE --depth 7 --seconds 6 --judge-depth 16 \
  --workers 2 --threads 2 --output outputs/null_depth7.jsonl
```

Poți alege și PVS, LMR sau CHECK_EXTENSIONS. Implicit se compară toate patru dezactivate cu toate patru activate. Celelalte componente rămân comune. Opțiunea --model acceptă numele unui model de producție. Fiecare proces folosește o copie de model și un Stockfish cu un fir de execuție. Bugetul de timp se aplică separat fiecărei variante. Ordinea variantelor alternează. Încărcarea sistemului poate schimba adâncimea atinsă.

Aceeași comandă reia rularea de la ultima poziție salvată. Folosește alt fișier la schimbarea codului, greutăților, dispozitivului sau versiunii Stockfish. Pentru un raport intermediar rulează

```bash
venv/bin/python -m evaluation.benchmarks.suite_report outputs/suite_fast.jsonl
```

## Interpretare

Fiecare poziție este evaluată din perspectiva jucătorului la mutare. Stockfish caută liber, apoi caută separat cu fiecare mutare distinctă propusă, la aceeași adâncime. Pierderea este diferența față de referință, limitată inferior la zero. O valoare negativă a delta_cp favorizează varianta activată. Intervalul de 95% folosește 2.000 de reeșantionări ale perechilor. Pozițiile cu scor de mat în oricare dintre variante sau în referință sunt excluse din ambele medii și raportate separat. La puzzle-uri se verifică doar prima mutare.

Fișierul search_500.json este fix. Modulul evaluation.benchmarks.build_suite îl regenerează din CSV-urile locale. Se selectează primele poziții eligibile din jocuri distincte, cu 50 de poziții pe culoare și categorie. Deschiderile, pozițiile liniștite fără capturi și finalurile cu 6–10 piese provin din ultron_81m_shuffled.csv, cu evaluare inițială în limita a 65 cp. Tactica și apărarea provin din lichess_db_puzzle.csv după aplicarea primei mutări. FEN nu include istoricul repetițiilor. Datele pot coincide cu antrenarea. Suita măsoară regresii pe un set fix și nu estimează Elo.

## Verificarea mutărilor tactice

Pentru a compara selecția extinsă a șahurilor și capturilor și protecția mutărilor de rege față de versiunea precedentă, folosește

```bash
CHESS_INFERENCE_DEVICE=cpu venv/bin/python -m evaluation.benchmarks.run_suite \
  --feature TACTICAL --depth 5 --seconds 0.6 --judge-depth 12 \
  --workers 4 --threads 1 --output outputs/tactical_test.jsonl
```

Varianta off păstrează cele patru optimizări Alpha-Beta active. Opțiunea implicită all compară în continuare cele patru optimizări inițiale, cu aceeași configurație tactică pentru ambele variante. Pentru dezactivarea extensiei în joc setează CHESS_TACTICAL=0 la pornire.

## Rejucarea pozițiilor cu ceasurile Lichess

Din ai-engine, pentru cele 29 de decizii din mistakes.json, folosește exportul cu
anotări [%clk]. Pozițiile se potrivesc după ID, istoric, FEN și mutarea jucată.

```bash
CHESS_INFERENCE_DEVICE=cpu venv/bin/python -m evaluation.benchmarks.replay_mistakes \
  --clocks '../lichess_MiguelV2_BOT_2026-12-17 (1).pgn' \
  --depth 5 --output outputs/analysis/replay_clocks.json
```

Fiecare ceas este ultima valoare raportată înaintea mutării analizate, inclusiv
incrementul acordat anterior. Rezoluția depinde de export. Câmpurile wtime și
btime sunt în milisecunde, normal și maximum în secunde. Cu --clocks, bugetul
dinamic înlocuiește --seconds. Motorul folosește strategia model cu două fire
PyTorch, fără carte, calcul în fundal sau trafic de rețea. Stockfish evaluează
după alegerea mutării. Acest set măsoară decizii individuale, fără a estima Elo.

În clientul Lichess, strategiile model și hybrid cu adâncime peste 1 calculează
implicit până la 5 secunde pe timpul adversarului. Folosește --no-ponder pentru
dezactivare sau --ponder-seconds pentru ajustare. Parametrul --depth indică
adâncimea de bază. La increment de două secunde, motorul alocă cel mult
5 secunde la ceasuri egale și 7, 9, 12 sau 15 secunde la un avantaj de
20, 40, 60 sau 90 de secunde, cu interpolare între praguri. Bugetul scade
gradual pe măsură ce se consumă rezerva. Modelul folosește inițial 80% din
buget și poate extinde calculul în poziții tactice sau instabile. La cel mult 30 de
secunde pe ceas, limita scade la 1,3 secunde sau mai puțin. Căutarea adaptivă
poate adăuga până la două semimutări peste ținta calculată din ceasuri.

Pe macOS, botul verifică starea capacului înainte de provocări și folosește
caffeinate -i în timpul partidei. Ține capacul deschis până la final.
Aceste verificări rulează pe Mac, fără acces la starea capacului din Linux/Docker.

## Revizuirea partidelor Lichess

La terminarea unei partide, clientul CLI pune mutările în coada locală
`outputs/lichess_reviews/pending`. Un proces separat rulează Stockfish pe un
fir. Dacă motorul lipsește, partida rămâne pentru următoarea rulare a cozii.
Opțiunea `--no-review-games` dezactivează analiza automată.

În Admin → Benchmarks → Lichess mistakes sunt disponibile ultimele 100 de
poziții distincte cu pierderi de minimum 100 cp sau mat ratat, după filtrarea
la adâncimea 12 și reverificarea celor două mutări la 16. O pierdere de cel
puțin 200 cp este marcată ca blunder. Scorurile de mat sunt aproximări ale
arbitrului. Testul reia istoricul, fără carte de deschideri, cu bugetul din
Admin. Comparația cere același set de poziții. Inspect positions afișează
mutarea și scorul intern al fiecărei iterații complete de căutare Model/Hybrid.

### Inferență Miguel V2

Din ai-engine, instalează opțional dependențele pentru export și rulează comparația locală.

```bash
./venv/bin/python -m pip install --target outputs/inference_deps -r requirements-inference.txt
./venv/bin/python -m evaluation.benchmarks.inference_backends --threads 12 --repeats 7
```

Benchmark-ul folosește primele 128 de FEN-uri din miguel_agreement_games sau poziții
generate reproductibil dacă setul lipsește. Compară politica legală și valoarea cu
PyTorch CPU FP32. INT8 cuantizează numai straturile liniare. Core ML folosește
FP16 și lasă sistemul să aleagă unitățile de calcul. Raportul și modelele exportate
sunt în outputs/inference. Rulează din nou după schimbarea greutăților.

Pe Lichess, --inference-backend auto respectă CHESS_INFERENCE_DEVICE explicit.
În lipsa lui folosește recomandarea pentru același calculator, model, PyTorch
și număr de fire. Fără raport compatibil se păstrează selecția PyTorch.
Pentru a testa manual un export, folosește --inference-backend coreml sau onnx.

### MCTS mixt pe Apple Silicon

Cu --strategy mcts și --inference-backend auto, recomandarea locală mps și
un export network.mlpackage disponibil activează verificarea mixtă. Pentru
selecție explicită folosește --inference-backend mixed. Varianta mps păstrează
verificarea exclusiv în PyTorch. CHESS_INFERENCE_DEVICE explicit are prioritate
în modul auto.

MCTS evaluează loturile pe MPS. Verificarea Alpha-Beta reutilizează predicțiile
deja calculate și cere doar pozițiile noi de la Core ML, cu o limită de 7
semimutări și același termen de oprire. Predicțiile FP16 rămân locale verificării.
Dacă predicția eșuează, motorul revine la PyTorch în timpul disponibil.

Pentru comparație rulează `./venv/bin/python -m evaluation.benchmarks.mixed_review`
după export și generarea setului miguel_agreement. Rezultatele se scriu în
`outputs/benchmarks/miguel_agreement_games/mixed_depth7.csv`.

## Benchmark general în Admin

- Regression verifică 20 de decizii, inclusiv capturi riscante din partide, furci și conversia avantajului. O verificare eșuează la o mutare interzisă sau dacă lipsește soluția cerută. Alte mutări pot fi echivalente.
- Middlegame folosește 1.000 de FEN-uri fixe din setul local Miguel Agreement. Stockfish reevaluează la adâncimea aleasă.
- Overall combină Regression, Full și Middlegame, în această ordine. Media pe 1.610 cazuri acordă aceeași pondere fiecărui caz, inclusiv celor din categorii mai mari.
- Multi-Ponder reia 24 de replici din partide distincte cu istoricul mutărilor. Măsoară separat timpul de anticipare (maximum 7 s), prima predicție, acoperirea ramurilor pregătite, evaluările reutilizate și răspunsurile imediate. Pornește fără profil și fără arbore anterior. Nu măsoară adaptarea în timp sau efectul latenței rețelei.

Pentru analiza tactică MCTS recomand 2.000 sau 4.000 ms și 12.000 de simulări maxime. Căutarea scurtă poate sări verificarea tactică. Rulările folosesc CPU, 2 fire pentru model și batch 32. Ceasurile salvate au prioritate față de bugetul fix. Acoperirea replicilor se referă la mutările legale ale primilor cinci candidați măsurați. Pozițiile rezolvate direct nu intră în numitor.

Comparația pe perechi folosește diferența pierderii limitate în centipioni (nou minus vechi) cu un interval bootstrap de 95% pe poziții. Dacă intervalul include zero, rezultatul este neconcludent. Pozițiile din aceeași partidă pot fi corelate. Comparația include și schimbările de greutăți dacă apar între rulări. Rezultatul nu reprezintă o estimare de Elo.
