This is a [Next.js](https://nextjs.org) project bootstrapped with [`create-next-app`](https://nextjs.org/docs/app/api-reference/cli/create-next-app).

## Getting Started

First, run the development server:

```bash
npm run dev
# or
yarn dev
# or
pnpm dev
# or
bun dev
```

Open [http://localhost:3000](http://localhost:3000) with your browser to see the result.

You can start editing the page by modifying `app/page.tsx`. The page auto-updates as you edit the file.

This project uses [`next/font`](https://nextjs.org/docs/app/building-your-application/optimizing/fonts) to automatically optimize and load [Geist](https://vercel.com/font), a new font family for Vercel.

## Learn More

To learn more about Next.js, take a look at the following resources:

- [Next.js Documentation](https://nextjs.org/docs) - learn about Next.js features and API.
- [Learn Next.js](https://nextjs.org/learn) - an interactive Next.js tutorial.

You can check out [the Next.js GitHub repository](https://github.com/vercel/next.js) - your feedback and contributions are welcome!

## Deploy on Vercel

The easiest way to deploy your Next.js app is to use the [Vercel Platform](https://vercel.com/new?utm_medium=default-template&filter=next.js&utm_source=create-next-app&utm_campaign=create-next-app-readme) from the creators of Next.js.

Check out our [Next.js deployment documentation](https://nextjs.org/docs/app/building-your-application/deploying) for more details.

## Dependency maintenance (7 December 2026)

Next.js is pinned to 15.5.29. The lockfile updates Tailwind within major version 4
and compatible transitive dependencies. Overrides pin PostCSS 8.5.34 and ws 8.23.0
because Next/Engine.IO otherwise retain versions flagged by npm audit. Revisit
these overrides when upgrading their parent packages; do not remove them without
rerunning the audit and compatibility checks.

The resulting npm install audit reported zero known vulnerabilities. This is a
registry audit result, not a guarantee of application security. Validation includes
11 frontend regression tests and the production build/type checks. Live browser
and cross-service WebSocket checks remain outstanding.

Use `npm ci` to install the committed dependency graph. The Dockerfile uses it too;
.dockerignore excludes host node_modules, .next and local environment files so
COPY does not replace Linux dependencies with macOS artifacts. Next's tracing root
is explicitly this frontend directory, despite other lockfiles in the repository.

## Local Admin integration check

Start the AI API on loopback port 5050 and the gateway on loopback port 8080,
then run from this directory:

```sh
node scripts/check-admin-integration.cjs
```

The check reads ../ai-engine/.admin-token without printing it, creates its own
admin session, checks REST through the real gateway (including CORS and cookie
forwarding), connects the actual JS Socket.IO client over websocket and polling,
and checks logout/disconnection. It performs no training, promotion or game writes.
The script closes its clients/session afterward. It is an opt-in live check, not
part of npm test, and requires the configured local services.

The Admin dashboard now relies on its server-verified administrator session;
it does not additionally redirect to ordinary user login. The regular user route
protection remains unchanged on other pages. A session check started before login
or logout cannot overwrite that newer action.

The local integration check now passes using Gunicorn's threaded worker. Start
it with `./venv/bin/python serve.py` from ai-engine. The earlier Werkzeug
`write() before start_response` assertion was not present during the repeated
REST/WebSocket/polling/logout check or shutdown. This remains a protocol integration
check, not an authenticated browser UI test.

## Browser and container verification

A real Admin browser check covered unlock, a one-epoch CSV run capped at 512 rows,
completion, history/validation metrics after refresh, and locking Admin again.
The run created an isolated candidate and did not promote it. The mobile check at
390×844 exposed intrinsic select/grid overflow; grid tracks and form controls now
shrink to the viewport. CSV training no longer renders an empty game-result card.
12 frontend tests and the rebuilt Docker image passed; a temporary UI container
served /admin successfully. Screenshots are in /tmp/chess-admin-desktop-verified.jpg
and /tmp/chess-admin-mobile-verified.jpg. Full gameplay and load testing remain
separate tasks. One initial invalid-key attempt displayed a timeout despite a
backend 401; subsequent valid login and logout succeeded.

### Verificare gateway și jocuri (7 decembrie 2026)

Cu API-ul AI și gateway-ul pornite, `node scripts/check-admin-integration.cjs`
verifică inclusiv corpul JSON al unui login 401 (regresie pentru timeout-ul din
browser), CORS, cookie, Socket.IO și logout. Gateway-ul utilizează transportul
JDK HTTP și gestionează singur antetele CORS și lungimea răspunsului.

Din `ai-engine`, rulează `./venv/bin/python scripts/check-game-integration.py`
pentru o partidă PvP până la mat, reconectare, conflicte de culoare și câte trei
răspunsuri legale ale motorului real pentru ambele culori. Scriptul creează doar
sesiuni cu identificatori unici; acestea expiră la TTL sau la oprirea serverului.

Dacă serviciul Metal macOS nu poate compila operațiile MPS, pornește API-ul cu
`CHESS_INFERENCE_DEVICE=cpu ./venv/bin/python serve.py`. Opțiunea controlează
inferența ChessAI; nu schimbă configurarea antrenorului CSV. Valoarea implicită
`auto` păstrează selecția MPS/CUDA/CPU. Alte valori acceptate: `mps`, `cuda`.

### Acces LAN prin Docker

UI folosește implicit `/api/...` pe aceeași origine, către gateway prin proxy-ul
Docker. Socket.IO folosește tot aceeași origine publică. Instrucțiuni de pornire,
porturi și verificare: [deploy/README.md](../deploy/README.md).

### Puzzle-uri, spectatori și guest

`/play` permite jocul fără cont; identitatea guest se păstrează în browser,
inclusiv pe HTTP în LAN. Rezultatele guest nu se trimit către statisticile unui cont.
Profilul și statisticile personale necesită autentificare.

`/puzzles` citește aleator poziții din `ai-engine/training-data/lichess_db_puzzle.csv`,
fără a încărca întregul CSV în memorie. Poți filtra ratingul, cere un indiciu și
rezolva continuarea; adversarul răspunde automat. Sesiunea expiră după o oră.
Validarea urmărește linia soluției din CSV, nu analizează alternative echivalente.

`/watch` afișează partidele PvP active și permite configurarea separată a albului și negrului: oricare dintre cele patru
modele de producție cu strategie Model/MCTS, sau Stockfish cu ținte UCI Elo din intervalul raportat de motor.
Sunt acceptate model–model, model–Stockfish și Stockfish–Stockfish, inclusiv
același model cu strategii diferite. Butonul de inversare schimbă culorile. Nivelurile sunt citite din motor prin `/api/game/live/options`. Valorile din afara
intervalului nativ sunt respinse; nu se mai aproximează Elo prin Skill Level.
Tabla de spectator este doar pentru vizionare. Creatorul poate opri partida AI.
Se pot rula maximum două transmisiuni AI simultan, fiecare limitată la 15 minute
sau 240 de semimutări. Sesiunile sunt în memorie și dispar la repornirea API-ului.
Toate cererile UI folosesc `/api/game/...` prin proxy-ul către gateway.

### Move review and history

The play screen shows each side's latest move grade and grades in the clickable
move list. History buttons show the initial position, previous/next ply, or live
play; historical positions are read-only and use the recorded FEN/check state.

Grades are local estimates, not Chess.com classifications. A small explicit
opening repertoire supplies book moves. Other moves use equal, bounded Stockfish
analysis before/after the move: losses up to 50 centipawns are good, 51–199 are
average, and 200+ are blunders. Brilliant is a conservative heuristic for a
uniquely strong move offering valuable material, with at most 15 centipawns lost;
it is not a proof of a sound sacrifice. Missing/failed analysis is shown as
unavailable. Analysis runs on a bounded background queue; responses return pending grades immediately, and board polling refreshes them. Player moves and AI replies use separate requests so the accepted player move is displayed before the AI responds.

### Modele de producție

Jocurile AI pornesc implicit cu Miguel V2 (`miguelV2_best.pth`). Selectorul din
New Game și din partida activă oferă DaniBot (Începător), Norisor V1 (Mediu),
Norisor V2 (Avansat) și Miguel V2 (Campion), cu strategii Model/MCTS.
Nivelurile sunt etichete de dificultate, nu ratinguri Elo măsurate.

`GET /api/game/models?matchId=...` returnează catalogul, disponibilitatea,
modelul activ și strategia. `POST /api/game/models` primește `matchId`, `modelId`
(numele unui fișier din catalog) și `strategy` (`model` sau `mcts`). Schimbarea
este locală partidei și păstrează poziția. Actualizează referința MCTS, setează
c_puct la 1.5 pentru DaniBot / 0.75 pentru celelalte modele și golește arborele
și cache-ul de evaluări. Greutățile se încarcă prin `load_chessnet_auto`.

### Estimare Elo comparabilă cu Live

`estimate_elo.py` folosește ținte `--min-elo`, `--max-elo`, `--elo-step`,
în locul vechilor `--min-level`/`--max-level`. Stockfish rulează implicit cu
1 thread și 0.1 secunde/mutare, ca în Live; `--threads 8` se aplică PyTorch.
MCTS folosește implicit 200 de simulări și calibrarea modelului. Partidele
neterminate la limita de semimutări sunt raportate separat, excluse din scor.
Rezultatele schema_version=2 folosesc ținte UCI Elo drept chei și nu sunt
comparabile direct cu vechiul tabel Skill Level. Estimarea este relativă la
aceste ținte și condiții de calcul, nu un rating FIDE sau Chess.com garantat.
