# Docker și acces din rețeaua locală

Din rădăcina repository-ului (directorul cu `docker-compose.yaml`):

```sh
sh deploy/bootstrap.sh
docker compose up -d --build --wait --wait-timeout 300
docker compose ps
```

Scriptul generează doar fișiere lipsă (.env, .progress-key și ai-engine/.admin-token). Păstrează secretele existente. Dacă migrezi conturi și bazele de date, păstrează valoarea originală password.encoder.secret în configurația locală sau în CHESS_ENCODER_SECRET. Nu o regenera pentru utilizatorii existenți.

Modelele de producție din ai-engine/models/production nu sunt în Git. Pune fișierele .pth înainte de build. Puzzle-urile necesită CSV-ul montat în ai-engine/training-data.

Toate cele 14 servicii de bază au healthcheck. /healthz indică procesul AI pornit și /readyz verifică și Redis. Folosește `docker compose logs --tail 80 NUME_SERVICIU` pentru diagnostic. Actuator folosește portul intern 9091 în configurația de monitorizare. Restartul automat se aplică proceselor oprite, iar starea unhealthy singură nu repornește un container.

GitHub Actions verifică Maven, Next.js, testele Python fără greutăți private, configurațiile Compose și pornirea payment-be fără chei. Vezi [Premium](../docs/PAYMENTS.md) pentru activarea ulterioară.

De pe laptopul server: `http://localhost:3000`.
De pe alt laptop din aceeași rețea: `http://IP_LAN_SERVER:3000`.
La verificarea din 8 decembrie 2026, IP-ul serverului era `192.168.1.166`.
IP-ul poate fi schimbat de router; nu este introdus în cod sau în build.

Dacă portul 3000 este deja ocupat:

```sh
CHESS_HTTP_PORT=13000 docker compose up --build -d
```

În acest caz, ambele laptopuri folosesc portul 13000. Permite portul ales în
firewall-ul serverului dacă accesul de pe celălalt laptop este blocat. Rețeaua Wi-Fi
nu trebuie să izoleze clienții între ei (de exemplu unele rețele Guest).

## Traseul cererilor

Imaginea AI exclude CSV/PGN, arhivele și checkpointurile de antrenare. Include
cele patru modele de producție: `danibot.pth`, `norisor.pth`,
`norisorV2_best.pth` și `miguelV2_best.pth`. Folderul local
`ai-engine/training-data` este montat read-only în `/app/training-data`, inclusiv
`lichess_db_puzzle.csv` pentru puzzle-uri. Dataseturile de training necesare în
Docker se pun în acest folder și se referă prin calea din container; CSV-urile
aflate direct în `ai-engine` nu mai sunt copiate în imagine.

Dacă un build anterior a eșuat cu `no space left on device`, poți elibera cache-ul
de build nefolosit cu `docker builder prune`, apoi relua `docker compose up --build -d`.
Comanda de prune cere confirmare și elimină cache-ul nefolosit pentru build-uri,
fără să șteargă dataseturile locale sau volumele de baze de date.

- Browser → aceeași origine, `/api/...` → Nginx → **gateway-api** → serviciul intern.
- Browser → aceeași origine, `/socket.io/...` → Nginx → serverul Socket.IO al AI.
  Acesta este canalul live pentru Admin; gateway-ul MVC existent proxy-ează HTTP,
  nu WebSocket. Browserul nu cunoaște adresa sau portul serviciului AI.
- Pagini și resurse statice → Nginx → Next.js.

Adresele dintre containere rămân interne (`gateway-api:8080`, `ai-engine:5050`
etc.). UI folosește adrese relative; nu necesită variabile `NEXT_PUBLIC_*` cu IP-ul
serverului. Dacă ai definit asemenea override-uri într-un mediu de build extern,
elimină-le pentru configurația Docker implicită.

Numai proxy-ul web este public în LAN. Porturile auxiliare deja existente sunt
legate la `127.0.0.1` pentru diagnostic de pe server. Nu schimba această legare
pentru a face UI-ul accesibil; folosește portul proxy-ului.

`CHESS_TRUST_PROXY=1` este activ în containerul AI. Proxy-ul rescrie antetele de
origine publică, iar gateway-ul le transmite mai departe. Admin verifică originea
exactă și păstrează autentificarea cu cookie HttpOnly/SameSite. Nu este necesar un
wildcard CORS pentru LAN. Configurația livrată este HTTP pentru LAN; pentru acces
prin internet folosește un terminator HTTPS și `CHESS_SECURE_COOKIES=1`.

## Verificare

```sh
docker compose ps
docker compose logs --tail=80 web-proxy gateway-api ai-engine
CHESS_TEST_URL=http://IP_LAN_SERVER:3000 node chess-web-ui/scripts/check-admin-integration.cjs
```

Scriptul necesită dependențele Node locale și citește cheia Admin locală fără să o
afișeze. Verifică login, cookie, răspunsul la cheia invalidă, REST protejat,
WebSocket, polling și logout. În dezvoltare fără Docker, Next.js trimite `/api`
către `GATEWAY_INTERNAL_URL` (implicit `http://127.0.0.1:8080`) și `/socket.io`
către `AI_INTERNAL_URL` (implicit `http://127.0.0.1:5050`). Acestea sunt destinații
server-side; browserul continuă să folosească aceeași origine.

Validare efectuată: imagini Docker UI/gateway/AI, proxy Nginx și testul de mai sus
prin loopback și IP LAN pe portul temporar 13000. Containerele de verificare au
fost eliminate la final, fără modificarea volumelor de baze de date. Nu s-a testat
fizic un al doilea laptop și nici întregul flux users/matchmaking cu baze de date.

Pentru Grafana, Prometheus și replici UI și gateway vezi [ghidul de monitorizare](../docs/MONITORING.md).

## Versiuni și date persistente

Instalările noi prin `sh deploy/bootstrap.sh` folosesc MySQL 8.0.46. Un fișier .env existent fără CHESS_MYSQL_VERSION păstrează imaginea 8.0.4 pentru a evita pornirea automată a unui server nou pe volume vechi. Verifică versiunea reală prin SELECT VERSION(). Pentru 8.0.4, exportă logic bazele users, game și stats, restaurează-le pe volume noi și validează datele înainte de a schimba CHESS_MYSQL_VERSION. Păstrează volumele originale pentru revenire. Consultă [versiunile acceptate pentru upgrade](https://dev.mysql.com/doc/refman/8.0/en/upgrade-paths.html).

Pentru dezvoltare folosește Java 21, Node 24 și Python 3.13. Într-un mediu Python vechi elimină metapachetul python-chess 1.999 dacă este prezent, deoarece impune chess sub 2. Instalează apoi pachetele din requirements.txt și recompilă extensiile cu `python setup_cython.py build_ext --inplace --force`. Docker și CI folosesc varianta CPU a PyTorch. UI se instalează cu `npm ci` din chess-web-ui.
