# Docker și acces din rețeaua locală

Din rădăcina repository-ului (directorul cu `docker-compose.yaml`):

```sh
docker compose up --build -d
```

Sunt necesare configurația existentă `.env` pentru bazele de date/RabbitMQ și cheia
Admin locală `ai-engine/.admin-token`. Păstrează cheia existentă. Dacă instalezi
proiectul de la zero și fișierul lipsește, creează o cheie aleatorie de minimum
32 de caractere, salvată în acel fișier cu permisiuni doar pentru proprietar.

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
