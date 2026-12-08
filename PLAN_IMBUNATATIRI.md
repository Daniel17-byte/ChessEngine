# Plan de îmbunătățire ChessEngine

Audit de cod: 30 octombrie 2026. Plan bazat pe implementarea locală, fără lansarea unui antrenament sau verificare vizuală în browser. Observațiile de UI provin din componente și CSS. Ordinea etapelor exprimă prioritatea, nu o estimare de durată.

## Ce există deja

- Trainer CSV cu streaming, prefetch, amestecarea chunk-urilor, warmup, cosine decay, validare top-1/top-5, checkpoint și model best.
- Antrenare alternativă prin ArchiveAlpha, MirrorMatch și Stockfish.
- Panou Admin cu start/stop, progres, metrici și estimare Elo.
- Joc AI/PvP, matchmaking, promovare, întoarcerea tablei și rezultat de partidă.
- Teste frontend pentru corecțiile recente de identitate PvP, resetare și gestionarea mutărilor/rezultatului.

## Etapa 1 — Corectitudinea datelor și reluarea antrenării (P0)

Constatări:
- `ai-engine/lichess_2200plus_fen_move.csv` are doar FEN,Move. Trainerul CSV dezactivează corect loss-ul value în acest caz; această rulare nu învață evaluarea poziției din rezultatul partidei.
- Exportul PGN suportă Result, dar nu exportă un GameId explicit. Separarea train/validation deduce granițele partidelor din scăderea numărului de semimutări; este fragilă după deduplicare sau reordonare.
- Rezultatele necunoscute sunt convertite la 0.0, echivalentul unei remize.
- Resume memorează numărul de poziții procesate, dar chunk-urile sunt amestecate. Un offset numeric nu identifică exact exemplele deja consumate; pot apărea omisiuni și repetări.
- Checkpoint-ul nu salvează stările RNG sau GradScaler și nu verifică identitatea datasetului la reluare. Salvarea se face direct peste fișierele destinație.

Lucrări:
1. Export FEN,Move,Result,GameId, cu raport de partide incomplete sau invalide.
2. Split stabil după GameId și un set de test separat. Audit de poziții identice între seturi și reguli explicite pentru deduplicare.
3. Excluderea sau mascarea targeturilor value necunoscute; nu etichetarea lor drept remiză.
4. Reluare bazată pe o ordine reproductibilă și un cursor corect, cu starea bufferului/RNG/scaler sau checkpoint-uri la granițe care permit reluare sigură.
5. Identificator de dataset, configurație și mapping de mutări în checkpoint; refuz explicit la incompatibilitate.
6. Salvare atomică prin fișier temporar și înlocuire, păstrând ultimul checkpoint valid.

Acceptare: teste cu dataset sintetic pentru split, value din perspectiva ambelor culori, date invalide, salvare întreruptă și secvența exemplelor înainte/după resume. Testarea echivalenței numerice se face pe CPU determinist, cu toleranță documentată.

## Etapa 2 — Controlul antrenării și integrarea în Admin (P0)

Constatări:
- API-ul oferă mirror_match, stockfish_trainer și archive_alpha, dar nu train_csv_danibot.
- run_mirror_match_training primește max_moves, white_strategy, black_strategy și fen_type, însă comanda subprocess construită nu le include.
- Stop schimbă un flag; terminarea procesului depinde de citirea următoarei linii din stdout. Statusul final poate fi suprascris cu Training completed.
- Statusul este ținut în memorie, iar unele metrici sunt extrase din mesaje text cu regex.

Lucrări:
1. Validare strictă a parametrilor și teste pentru comenzile generate.
2. Manager de joburi cu run_id, control direct al procesului și stări queued/running/stopping/stopped/completed/failed.
3. Stop care salvează progresul când trainerul permite și raportează adevărul despre terminare; verificarea exit code.
4. Integrarea trainerului CSV, selectarea datasetului și a checkpoint-ului în Admin.
5. Evenimente structurate JSON pentru metrici, păstrate pe disc, cu reconciliere după restart.
6. Un singur job de antrenare activ și politică explicită pentru evaluări concurente.

Acceptare: start/stop/restart, ieșire cu eroare și parametri invalizi testate cu procese scurte; nicio rulare eșuată afișată ca reușită.

## Etapa 3 — Evaluare și alegerea modelului (P1)

Constatări:
- Trainerul CSV produce danibot_best.pth, dar ChessAI încarcă danibot.pth.
- Evaluarea Elo folosește o mapare euristică între nivelul Stockfish și rating. Fișierul local raportează 1095 cu 10 partide/nivel; acest număr nu demonstrează un rating FIDE sau online.
- Logurile istorice au accuracy de antrenare; aceasta nu dovedește singură o creștere a forței de joc și nu identifică neapărat checkpoint-ul activ.

Lucrări:
1. Registru de modele: run_id, hash, dataset, configurație, metrici și checkpoint activ.
2. Păstrarea separată a modelului candidat și a celui folosit la joc; promovare și rollback explicite.
3. Benchmark fix: aceleași poziții de start, ambele culori, același buget de căutare și aceeași versiune a adversarului.
4. Raport victorii/remize/înfrângeri, incertitudine statistică, latență și buget de calcul; afișarea ratingului ca estimare internă.
5. Suită tactică și finaluri, plus comparație directă cu modelul anterior.

Acceptare: fiecare raport identifică exact modelul și condițiile; modelul nou nu devine automat activ doar fiindcă are loss mai mic.

## Etapa 4 — UI de joc (P1)

Priorități:
1. Tabla și comenzile încadrate pe ecran mobil, inclusiv landscape; pagina folosește înălțime fixă și overflow hidden, iar tabla are reguli separate vh/vw care trebuie testate împreună.
2. Stări vizibile: rândul tău, adversarul mută, AI calculează, conexiune pierdută, mutare respinsă și resetare eșuată.
3. Selectarea doar a pieselor proprii când este rândul jucătorului; evidențierea ultimei mutări și a destinațiilor legale dintr-o sursă compatibilă cu backend-ul.
4. Istoric SAN, navigare prin partidă și export PGN. Backend-ul trebuie să furnizeze istoricul autoritativ, inclusiv mutările adversarului.
5. Corectarea contorului de mutări: acum se incrementează la cererea locală, nu reprezintă întregul istoric.
6. Dialoguri accesibile: focus, Escape, etichete; control din tastatură pentru tablă și tratarea pointercancel.
7. Unificarea limbii, culorilor, butoanelor și mesajelor într-un set mic de stiluri reutilizabile.

Acceptare: verificare vizuală desktop/mobil, trasee complete AI și PvP, promovare, mat, deconectare și navigare din tastatură.

## Etapa 5 — Dashboard de antrenare (P1)

- Separare vizuală în Configurare, Rulare, Evaluare și Modele.
- Grafice train/validation loss, top-1/top-5 și value loss; nu o singură valoare accuracy ambiguă.
- Poziții/secundă, progres, timp scurs și ETA calculat din throughput observat; RAM/VRAM unde sunt disponibile.
- Istoric de rulări, comparație între două modele, loguri filtrabile și erori explicite.
- Indicatori de conexiune și abonamente WebSocket independente: acum conexiunea globală este împărțită între antrenare și Elo, iar cleanup-ul poate afecta ceilalți consumatori.
- Preseturi Test rapid / Antrenare / Evaluare, cu parametrii efectivi vizibili.

Acceptare: graficele și statusul se refac după refresh, fără metrici inventate sau pierderea statusului de eroare.

## Etapa 6 — Experimente de creștere a forței de joc (P2)

După stabilizarea datelor și benchmark-ului:
- Baseline supravegheat cu rezultate valide și evaluare separată.
- Comparație controlată cu/fără legal mask, păstrând datasetul și bugetul.
- Comparație policy-only / căutare cu value / MCTS, măsurând și timpul pe mutare.
- Etichete Stockfish pe un subset util de poziții, cu proveniență și buget de calcul documentate.
- Self-play pornit din cel mai bun model validat, replay buffer și evaluare înaintea promovării.

Nu stabilim dinainte o promisiune de Elo sau un număr mare de epoci. Fiecare experiment trebuie să aibă o ipoteză, un buget și un criteriu de succes.

## Primul pachet recomandat

Export GameId/Result + teste de split/resume, repararea parametrilor și a statusului start/stop, apoi UI pentru stări de joc și mobil. Integrarea CSV în Admin urmează după ce execuția și reluarea sunt fiabile. Abia apoi merită lansată o antrenare lungă și comparată cu baseline-ul.


## Progres implementare — primul pachet

Implementat și verificat:
- Export cu GameId stabil, filtrarea PGN-urilor cu erori și split după ID.
- Excluderea rezultatelor necunoscute din antrenarea value.
- Checkpoint v2: hash dataset/mapping, verificare configurație, RNG/scaler, salvare atomică și replay determinist pentru resume.
- Test CPU: aceleași ponderi după întrerupere la mijlocul epocii sau după ultimul chunk.
- Admin: validare parametri, limita transmisă ca --max-plies, opțiuni aliniate cu self-play MCTS, stop independent de stdout și verificarea exit code.
- UI: starea turei, erori, pierderea conexiunii PvP, selecția pieselor proprii și tabla responsive.
- Preview vizual al componentelor reale la 375×667 și 667×375; corectată deformarea grilei în landscape și fallback-ul fontului pentru piese.

Rămân: integrarea CSV în Admin, joburi persistente și metrici structurate, audit de poziții comune între seturi, test separat, benchmark/registru de modele, istoricul SAN/PGN și test end-to-end cu servicii live. Preview-ul vizual este izolat, cu stare de joc simulată; nu reprezintă o partidă completă în aplicație.


## Progres — CSV în Admin și istoric

Implementate: selecție CSV/batch size/test scurt, candidați izolați per run_id,
metrici JSON, log și metadate persistente, istoric de 50 de rulări și conexiuni
WebSocket independente pentru training și Elo. Verificate prin teste API/store,
build UI și un antrenament CLI real pe 4 poziții, cu rezultate în /tmp.

Rămân: resume din UI, recuperarea proceselor după restart, grafice comparative,
promovarea modelelor și testarea completă în browser cu gateway/autentificare.
După restart, workerii anteriori au status necunoscut; istoricul nu pretinde că
aceștia s-au oprit sau au fost recuperați automat.


## Progres — Resume și comparații

- Resume din Admin pentru CSV oprit/eșuat, cu configurația originală, log append
  și număr de încercări. Checkpoint lipsă sau worker necunoscut: cerere refuzată.
- Metrici istorice persistente (ultimele 2000 de evenimente), cu deduplicare la replay.
- Comparație între două rulări: validation loss și top-1 pe epoci; seturile fără
  exemple de validare nu produc puncte artificiale.
- Verificări: 31 teste Python, 7 teste frontend, build de producție; preview mobil
  al componentei de grafice cu date sintetice, fără scroll orizontal la 375 px.

Rămân: recuperarea proceselor după restart, promovarea/rollback-ul modelelor,
benchmark de joc și verificarea fluxului autentificat complet în browser.


## Progres — Model activ și rollback

- Admin: selecție best/final dintr-o rulare CSV finalizată, afișarea modelului activ
  și restaurarea modelului anterior.
- Snapshot-uri identificate prin SHA-256, manifest atomic și verificarea mapping-ului,
  arhitecturii, tensorilor finiți și unui forward pass.
- Partidele noi folosesc modelul promovat; partidele începute își păstrează ponderile.
- 38 teste Python, 7 teste frontend și build UI trecute; verificare suplimentară cu
  un model ChessNet real într-un registru temporar. Modelul live nu a fost schimbat.

Rămân benchmark-ul controlat de joc, recuperarea proceselor după restart și
verificarea fluxului autentificat complet în browser. Promovarea nu presupune
încă un prag automat de performanță.


## Progres — Benchmark policy reproductibil

- Admin: candidat CSV versus snapshot al modelului activ, deschideri fixe și
  culori inversate, start/stop și istoric persistent.
- Protocol explicit: un forward policy pe mutare, CPU, un thread; nu evaluează
  căutarea completă și nu produce Elo sau promovare automată.
- Raport cu hash-uri, poziții, mutări și timpi; partidele plafonate sunt nepunctate.
- 44 teste Python, 7 teste frontend, build UI; verificare reală de două partide
  scurte cu același model în ambele roluri, în /tmp.

Rămân o suită mai mare cu evaluare statistică pe perechi, benchmark pentru căutare,
coordonarea proceselor între restarturi și testarea autentificată în browser.


## Progres — MCTS și scor pe perechi

- Alegere policy/MCTS în Admin și CLI, buget egal de simulări, fără root noise
  sau reutilizarea arborelui; cache resetat înainte de fiecare partidă.
- Suită extinsă la 12 poziții legale și distincte, maximum 24 partide.
- Scor pe perechi complete și interval bootstrap descriptiv pentru minimum patru
  perechi punctate; perechile plafonate/incomplete sunt excluse explicit.
- 47 teste Python, 7 teste frontend și build UI; două rulări MCTS reale scurte
  au produs mutări și rezultate identice. Nu a fost efectuat un benchmark de forță
  complet și nu a fost promovat niciun model.

Rămân verificarea fluxului complet în browser, recuperarea/coordonarea proceselor
și un experiment de forță pe un set mai mare, reprezentativ, cu buget stabilit.


## Progres — Joburi persistente după restartul API

- Supervisor separat, receipt și log persistent per rulare; API-ul nu mai deține
  singura evidență a procesului sau a rezultatului.
- Lock POSIX comun și per job, moștenit de procese, pentru a evita joburile concurente.
- Recuperarea statusului/rezultatului după restart, stop prin fișier de control,
  status interrupted și resume CSV când jobul a fost întrerupt.
- Polling de status în Admin pentru joburile recuperate fără emitent WebSocket.
- 53 teste Python, 7 teste frontend, build UI și benchmark real scurt prin supervisor.

Fluxul autentificat în browser nu a fost verificat: gateway/frontend nu răspund
pe porturile locale, iar daemonul Docker este oprit. Nu au fost pornite/înlocuite
containere și nu au fost schimbate modelele active. Limitările supervisorului și
ale recuperării sunt documentate în CSV_TRAINING_README.md.

## Progres — Integrare Docker și integritatea progresului live

- Portul AI este acum 5050 în aplicație, Dockerfile, publicarea Compose și gateway,
  în acord cu adresa WebSocket folosită de Admin. Publicarea veche pe 5001 este eliminată.
- Debug/reloader dezactivat la pornire; mesajul de eroare Admin indică și gateway-ul.
- Cititorul de log păstrează liniile și caracterele UTF-8 scrise fragmentat, astfel
  încât evenimentele de antrenare nu sunt pierdute la parsare. Păstrează și ultima
  linie fără newline, iar resume sare corect peste logurile anterioare.
- Timeout-ul așteptării procesului include și închiderea supervisorului.
- Validare: 54 teste Python, 7 teste frontend, build Next.js și configurație Compose valide.

Rămân verificarea autentificată în browser și un benchmark de forță reprezentativ.
Daemonul Docker este în continuare oprit; configurația nu a fost verificată într-un
stack pornit. Nu au fost lansate antrenări lungi sau promovate modele.

## Progres — Admin la pierderea conexiunii

- Monitor comun pentru training și Elo: polling fără suprapunere, timeout REST
  de 10 secunde și ignorarea răspunsurilor pornite înaintea unui eveniment socket.
- Cleanup-ul ignoră răspunsurile întârziate după demontarea paginii.
- Valorile anterioare rămân vizibile cu avertizare când statusul nu este disponibil;
  start/resume sunt dezactivate până când statusul revine. Stop rămâne disponibil
  pentru un job afișat ca activ, cu protecție pe durata cererii.
- Comenzile Elo au feedback pentru eșec și stare de trimitere; statusul Elo este
  verificat periodic și prin REST. Configurația poate fi reîncărcată din pagină.
- 11 teste frontend trecute, inclusiv patru regresii pentru ordinea evenimentelor,
  reconectare, cereri eșuate și cleanup; build Next.js verificat.

Rămâne validarea acestui flux cu servicii pornite și autentificare reală în browser.

## Progres — Progres CSV vizibil după restartul API

- Joburile recuperate importă metricile și în timpul rulării, nu doar la terminare.
- REST și conectarea WebSocket returnează epocile, metricile și momentul inițial
  al pornirii, fără a prelua contoarele altui job din memoria API-ului.
- Importul din log ignoră evenimentele invalide/incomplete, actualizează seria
  într-o singură scriere și nu rescrie snapshot-urile identice.
- Teste pentru progres training/validation după recuperare, status WebSocket,
  stop recuperat, istoric final și evenimente corupte. Suita Python: 56 teste.

Recuperarea citește în continuare o coadă de maximum 1 MiB din log; nu reconstruiește
întregul istoric lipsă dacă API-ul a fost oprit mult timp. Fluxul autentificat în
browser și benchmark-ul de forță reprezentativ rămân de verificat.

## Progres — Coordonarea estimării Elo cu antrenarea

- Elo rezervă lock-ul comun înaintea pornirii și îl eliberează după închiderea
  motoarelor. Stop nu mai permite pornirea unei noi estimări peste worker-ul vechi.
- Oprire verificată între mutări; partidele anulate nu sunt punctate și nu apare
  o estimare finală după anulare. Motoarele sunt închise și la excepții.
- Parametri validați, erori API explicite în UI și detectarea Stockfish prin
  STOCKFISH_PATH/PATH plus locații uzuale macOS/Linux.
- Validare: 70 teste Python, 11 teste frontend și build Next.js trecute.

Încercarea de pornire Docker a eșuat cu kLSNoExecutableErr (executabil lipsă),
atât pentru Docker.app, cât și pentru aplicația sa internă. Stack-ul complet și
fluxul autentificat nu au fost pornite. Elo rămâne un worker fără recuperare după
restart, iar formula sa de estimare nu a fost recalibrată în această etapă.

## Progres — Punctarea corectă a partidelor Elo

- Partidele plafonate la 150 de semi-mutări sunt neterminate, nu remize; sunt
  excluse din scor și afișate separat în Admin.
- Nivelurile fără partide încheiate au scor null și nu intră în estimare sau în
  oprirea anticipată. Fără rezultate punctate nu se mai afișează un Elo numeric.
- Rezultatele se actualizează după fiecare partidă. Configurarea eșuată a nivelului
  Stockfish și mutările invalide opresc evaluarea cu eroare explicită.
- UI explică scorul și marchează estimarea drept euristică. Formula bazată pe
  niveluri nu este calibrată, iar excluderea partidelor plafonate poate introduce bias.
- Validare: 76 teste Python, 11 teste frontend și build UI. Noile cazuri folosesc
  poziții legale pentru mat, remiză, ambele culori și partide rămase în desfășurare.

Rămân benchmark-ul de forță reprezentativ și verificarea autentificată în browser;
blocajul Docker raportat anterior nu a fost rezolvat în această etapă.

## Progres — Audit de date și dataset pilot

- CLI audit_dataset.py: audit streaming cu index temporar SQLite, hash-uri,
  parametri de split, validarea pozițiilor/mutărilor/rezultatelor, duplicate și
  suprapuneri între train și validation. Split-ul este comun cu trainerul.
- Scanarea primelor 20.000 de rânduri vechi confirmă lipsa Result și GameId;
  raportul marchează explicit că nu acoperă tot fișierul.
- Export nou din primele 200 de partide ale PGN-ului local 2500+: 18.030 poziții,
  audit complet fără rânduri invalide. CSV-ul vechi rămâne nemodificat.
- La fracția implicită 1%: 17.928 train / 102 validation, șase poziții comune.
  Pilotul verifică fluxul; validarea este prea mică pentru concluzii de forță.
- 84 teste Python trecute, inclusiv opt cazuri de audit. Rapoarte JSON păstrate
  în ai-engine/dataset_reports; comenzile de regenerare sunt documentate.

Următorul pas pentru date: set de test separat, reguli de deduplicare/suprapunere
și export reprezentativ mai mare, înaintea antrenării și benchmark-ului complet.

## Progres — Set de test separat și împărțire explicită

- prepare_dataset.py produce versiuni noi cu train/validation/test, development.csv
  și manifest cu hash-uri. Refuză datele invalide, rezultatele contradictorii și
  seturile goale, fără să publice un export parțial sau să suprascrie versiuni.
- Împărțire deterministă pe GameId; deduplicare poziție/mutare/rezultat în set și
  eliminarea pozițiilor comune din evaluare. Train are prioritate, apoi validation.
- Trainerul și auditul respectă coloana Split; rândurile test nu intră în training
  sau validare. Admin identifică dataseturile cu împărțire explicită.
- Pilot verificat: 14.309 train / 1.115 validation / 1.807 test, zero poziții comune;
  799 rânduri eliminate. Development este disponibil ca pilot_2500_prepared.csv.
- Test real CPU pe 32+32 poziții: value head activ, validare și checkpoint salvate
  separat. Nu s-a schimbat modelul activ și nu s-a evaluat setul test.
- 89 teste Python, 11 teste frontend și verificarea build-ului UI.

Rămân evaluarea dedicată pe test, extinderea datasetului și un experiment de forță
reprezentativ. Filtrarea pozițiilor schimbă distribuția evaluării și este documentată.

## Progres — Stabilizare mediu și protecție Admin (7 decembrie 2026)

- PyTorch 2.7.1 reinstalat în venv: biblioteca lipsă este reparată și operațiile
  tensoriale funcționează. Suita completă Python: 92 teste trecute.
- Toate rutele Admin sunt protejate în backend; sesiune administrativă separată,
  cookie HttpOnly/SameSite, expirare la opt ore și protecție Socket.IO inclusiv logout.
- UI are formular de deblocare Admin și blocare explicită. Contul normal nu oferă
  automat acces administrativ. Cheia locală nu este salvată în browser sau Git.
- Volume Docker pentru training_runs, benchmark_runs, model_registry și job_runtime;
  port AI pe loopback și .dockerignore pentru secrete/artefacte locale.
- Configurația Compose validată fără pornirea/recrearea containerelor. Migrarea
  datelor existente și verificarea autentificată completă necesită stack-ul pornit.
- npm ci a reconstruit dependențele UI din lockfile, fără actualizarea versiunilor.
  npm raportează 9 vulnerabilități în arborele instalat; trierea și actualizarea
  dependențelor rămân necesare înaintea expunerii publice.

## Progres — Remedierea auditului npm (7 decembrie 2026)

- Next.js 15.3.4 → 15.5.29, Tailwind 4.3.5 și actualizări tranzitive compatibile.
- Overrides documentate pentru PostCSS 8.5.34 și ws 8.23.0, fără downgrade Socket.IO
  sau migrare forțată la Next 16. Auditul după instalare: zero vulnerabilități raportate.
- 11 teste frontend și build de producție trecute. Docker folosește npm ci;
  node_modules, .next și fișierele .env locale nu mai intră în contextul imaginii.
- Directorul de tracing Next este explicit, eliminând ambiguitatea lockfile-urilor.

Aceste verificări nu înlocuiesc testarea în browser cu serviciile pornite sau
verificarea imaginii Docker, care rămân de efectuat.

## Progres — Integrare Admin prin servicii reale

- Gateway Spring și API AI pornite temporar pe loopback fără Docker; verificare
  REST prin gateway, CORS/cookie și Socket.IO din clientul JS real.
- Login, acces protejat, transport websocket/polling și deconectare la logout
  verificate de scripts/check-admin-integration.cjs; sesiunea de test închisă.
- Eliminată redirecționarea redundantă la login obișnuit după deblocarea Admin.
  Corectată cursa dintre verificarea periodică a sesiunii și autentificare/logout.
- 12 teste frontend și build de producție trecute. Serviciile temporare oprite.
- Limitare observată: Werkzeug raportează write() before start_response la
  închiderea/respingerea unor WebSocket-uri. Clientul trece testul, dar serverul
  WSGI/WebSocket și logurile trebuie stabilizate înainte de utilizare publică.

Nu s-a verificat încă traseul autentificat în browser, nici fluxul complet AI/PvP.

## Progres — Server HTTP/WebSocket stabilizat

- Gunicorn 27.0.1 + simple-websocket 1.1.0, worker gthread unic cu 32 de fire;
  fără preload PyTorch sau socket global de management.
- Launcher serve.py implicit pe loopback; Docker și pornirea prin app.py folosesc
  același server. Imaginea trece la Python 3.11 pentru hashlib.file_digest.
- Repetat testul prin gateway real: REST, autentificare, WebSocket, polling și logout
  trecute. Logurile și oprirea nu mai conțin eroarea Werkzeug observată anterior.
- 92 teste Python, verificare configurație Gunicorn și Compose trecute. Serviciile
  pornite pentru verificare au fost oprite; nu s-au schimbat ponderile modelului.

Rămân verificarea UI în browser, construirea imaginii Docker și testele de încărcare;
configurația cu un worker nu pretinde scalare multi-proces.

## Progres — Browser autentificat și imagini Docker verificate

- Docker Desktop pornit; imagini ai-engine și chess-web-ui construite cu succes.
  Nu au fost recreate containerele Compose existente sau șterse volumele.
- 92 teste Python trecute în imaginea Linux, fără volume/rețea externă; configurația
  Gunicorn se încarcă. Imaginea UI pornește și servește /admin cu HTTP 200.
- Browser real: deblocare Admin cu o cheie temporară, pornire CSV cu 1 epocă și
  limită 512 poziții, finalizare, metrici în istoric după refresh și logout verificate.
- Run de verificare: c4043a9f8a3f4b3e97745c4ddd6e7a87. Candidatul și checkpoint-ul
  sunt păstrate în training_runs; modelul activ nu a fost promovat/schimbat.
- La 390×844, selectorul de strategie lărgea pagina la 655 px. Corectate grila,
  min-width și controalele; lățimea măsurată după corecție este 382 px în viewport
  de 390 px. Eliminat panoul gol de rezultat al partidei pentru training CSV.
- 12 teste frontend și build local/UI Docker trecute după corecție. Capturi
  desktop/mobil salvate în /tmp/chess-admin-*-verified.jpg.
- Serviciile temporare au fost oprite; cheia persistentă nu a fost modificată.

Aceste verificări acoperă fluxul Admin descris, nu întregul joc AI/PvP, promovarea
unui model, toate serviciile Compose sau rezistența la încărcare. La prima încercare
cu o cheie invalidă, browserul a afișat timeout deși backend-ul a returnat 401;
login-ul valid și operațiile ulterioare au funcționat. Mesajele de eroare la conexiuni
lente merită verificate suplimentar.

## Verificare AI/PvP și remediere gateway — 7 decembrie 2026

- Rezolvat timeout-ul pentru cheia Admin invalidă: transport JDK HTTP în gateway,
  fără retransmiterea Content-Length sau a antetelor CORS din upstream.
- Confirmat în browser: mesajul `Invalid admin key` apare fără timeout.
- Mutările UCI malformate întorc 400 fără modificarea tablei.
- PvP respinge ocuparea unei culori existente și schimbarea culorii la reconectare;
  endpoint-ul legacy de culoare nu mai poate ocoli înregistrarea PvP.
- Test real prin gateway: mat în PvP, reconectare cu tabla păstrată, AI pentru
  ambele culori (trei răspunsuri legale fiecare), izolare între partide.
- Adăugat CHESS_INFERENCE_DEVICE pentru selecție explicită; testul real a trecut pe
  CPU. MPS în sesiunea de verificare a oprit worker-ul cu SIGABRT din cauza
  MTLCompilerService indisponibil. Accelerarea Metal nu este considerată validată.
- Validare: 101 teste Python, 12 frontend, 2 gateway; integrare Admin HTTP/Socket.IO.
- Testele AI/PvP de mai sus sunt prin HTTP; fluxul vizual complet cu două conturi,
  matchmaking și înregistrarea rezultatului în servicii rămâne separat de acestea.

## Training și interfață de joc — 8 decembrie 2026

Implementat:
- Alegerea dispozitivului pentru training CSV în Admin și CLI (`--device auto|cpu|mps|cuda`).
  Configurația este păstrată pentru reluarea din Admin; acceleratoarele indisponibile
  produc o eroare explicită. Inferența rămâne configurată separat.
- Rulare CPU reală, o epocă / 128 poziții de training și 128 de validare, model,
  best model și checkpoint salvate separat în `ai-engine/training_checks/ui_training_20261208`.
  Încărcarea checkpoint-ului complet a fost verificată; testele automate verifică și
  reluarea întreruptă cu aceleași greutăți finale. Modelul activ nu a fost promovat.
- Istoric SAN din backend și evidențierea ultimei mutări, inclusiv PvP și tablă întoarsă.
- Undo doar în partidele AI active: retrage mutarea omului și răspunsul motorului,
  păstrând deschiderea AI dacă omul joacă negru. După încheiere, rezultatul rămâne final.
- Sesiuni AI distincte per partidă; operațiile pe aceeași tablă sunt serializate.
- Spațiu de joc cu fundal închis, tablă verde-crem, panou lateral și controale responsive.
- Corectată selectarea prin click, care era anulată de handlerul de drag.

Verificări: 106 teste Python, 14 frontend; mutare → răspuns real AI → undo → altă
mutare în browser, plus flip și viewport 390px. Verificarea vizuală a folosit temporar
componentele reale într-o pagină locală izolată, eliminată după verificare; autentificarea
și matchmaking-ul nu au fost retestate prin această pagină.

Recomandări UI pentru următoarea etapă: indicarea mutărilor legale, săgeți desenate pe
 tablă, sunete opționale, navigare prin istoricul partidei și afișarea pieselor capturate.
