# Autentificare prin gateway

Utilizatorii existenți trebuie să se autentifice din nou după actualizare. Interfața verifică sesiunea la pornire și la revenirea în tab. În sessionStorage rămân doar UUID-ul și numele de afișat pentru identificarea în joc.

## Configurare

În dezvoltare, users-be generează o cheie aleatorie la pornire dacă `CHESS_JWT_SECRET` lipsește. Pentru o cheie stabilă generează local 32 de octeți prin `openssl rand -base64 32` și setează `CHESS_JWT_SECRET` în mediul users-be sau în fișierul local .env folosit de Compose. Nu publica fișierul. La schimbarea cheii, cookie-urile de acces vechi devin invalide. Sesiunile persistente se pot reînnoi.

Pentru producție folosește HTTPS și setează `CHESS_SECURE_COOKIES=true`. În dezvoltare pe HTTP valoarea implicită este false. Portul public al aplicației rămâne cel al proxy-ului web. Nu expune direct serviciile în internet.

Hibernate folosește configurarea existentă pentru crearea tabelului login_sessions și a constrângerii unice pentru username. Înainte de deploy verifică numele duplicate și rolurile ADMIN existente, în special pe baze create cu vechiul API. Rolurile vechi își păstrează ordinea în baza de date. CLIENT apare în API drept USER. Conturile noi primesc USER. PREMIUM și ADMIN se atribuie doar prin administrarea bazei. Panoul AI păstrează autentificarea sa separată cu cheia de administrare.

## Flux

- POST /api/users înregistrează și autentifică. Trimite username, password și email. Parola nouă are minimum opt caractere.
- POST /api/users/authenticate autentifică utilizatorul. Cookie-ul JWT de acces este valabil 15 minute. Token-ul opac de reînnoire este valabil cel mult șapte zile de la autentificare. Ambele cookie-uri sunt HttpOnly și SameSite=Strict.
- GET /api/users/me returnează profilul curent. POST /api/users/refresh rotește token-ul de reînnoire. POST /api/users/logout revocă sesiunea.
- Cererile de modificare pentru conturi, statistici, checkout și matchmaking cu cont folosesc antetul X-Chess-Request cu valoarea 1. Gateway-ul limitează autentificarea și înregistrarea împreună la 20 de cereri pe IP pe minut, pe instanță.
- GET /api/users și simularea de mesaje sunt rezervate administratorilor. Citirea, modificarea și ștergerea unui profil cer proprietarul sau un administrator. PUT necesită numele existent și parola nouă și invalidează sesiunile. Modificarea numelui este blocată cât timp statisticile folosesc numele ca identificator.
- Scrierea statisticilor solicită proprietarul sau un administrator. Rezultatul este încă raportat de UI. Coada acceptă UUID-ul contului confirmat de users-be sau un identificator Guest. Identitatea Guest rămâne locală și nu echivalează cu o sesiune verificată.

## Exemplu local cu un cont de test

```bash
CHESS_COOKIE_JAR=$(mktemp)
chmod 600 "$CHESS_COOKIE_JAR"
curl -c "$CHESS_COOKIE_JAR" -H 'Content-Type: application/json' -H 'X-Chess-Request: 1' \
  --data-binary @- http://localhost:8080/api/users/authenticate
```

Introdu JSON-ul cu username și password pe intrarea standard și apasă Ctrl+D. Folosește fișierul doar pe durata testului.

```bash
curl -b "$CHESS_COOKIE_JAR" http://localhost:8080/api/users/me
curl -b "$CHESS_COOKIE_JAR" -c "$CHESS_COOKIE_JAR" -H 'X-Chess-Request: 1' -X POST http://localhost:8080/api/users/refresh
curl -b "$CHESS_COOKIE_JAR" -H 'X-Chess-Request: 1' -X POST http://localhost:8080/api/users/logout
rm -f "$CHESS_COOKIE_JAR"
```
