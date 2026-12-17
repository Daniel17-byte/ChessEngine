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
