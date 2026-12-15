# Modulele Java și documentația API

## Build local

Rulează din rădăcina ChessEngine cu Java 21 și Maven 3.9.

```bash
mvn clean verify
mvn -pl gateway-api -am package
mvn -f common/pom.xml install
```

Primele două comenzi rezolvă automat modulele din proiect. Ultima instalează bibliotecile locale pentru rularea separată a unui serviciu din propriul director. Repet-o când modifici bibliotecile și lucrezi în afara build-ului din rădăcină.

- `common/pom.xml` grupează bibliotecile și definește compilarea Java 21.
- `parent/pom.xml` adaugă setările Spring Boot pentru cele șase aplicații, Springdoc și versiunile dependențelor.
- `common-dto` conține tipurile de răspuns API.
- `common-events` conține mesajele RabbitMQ de matchmaking. Pachetele Java originale rămân pentru compatibilitate cu identificatorii de tip din mesaje. Doar matchmaking-be depinde de aceste clase.
- `common-security` setează antete HTTP și validează formatul ID-ului de cerere. Autentificarea și autorizarea rămân responsabilitatea serviciilor.
- `common-exceptions` gestionează excepțiile din Spring MVC. Răspunsurile explicite ale controllerelor și erorile HTTP primite de gateway de la servicii își păstrează formatul.

## Swagger UI

Pornește serviciile și deschide [Swagger UI pe gateway](http://localhost:8080/swagger-ui/index.html).
Selectorul include Gateway, Users, Stats, Matchmaking și Payments. Fiecare specificație este încărcată la cerere. Serviciul ales trebuie să ruleze.
Gateway folosește `/v3/api-docs` pentru propria schemă și `/v3/services/{service}` pentru cele patru servicii, cu identificatorii `users`, `stats`, `matchmaking` și `payments`.
Operațiile din Swagger se execută pe gateway și pot modifica date reale.

[Game BE](http://localhost:8084/swagger-ui/index.html) are o interfață separată. Gateway direcționează `/api/game/**` către AI Engine în Python. Acea implementare nu face parte din schemele Java.
În Compose, porturile Swagger sunt legate la 127.0.0.1. Pentru dezactivare setează `SPRINGDOC_API_DOCS_ENABLED=false` și `SPRINGDOC_SWAGGER_UI_ENABLED=false` în mediul fiecărui serviciu Java.

## Erori și diagnostic

Un exemplu de răspuns la o cerere invalidă este

```json
{"status":400,"error":"BAD_REQUEST","message":"Bad Request","requestId":"chess-42"}
```

Clientul poate trimite `X-Request-ID` cu 1–64 caractere ASCII din litere, cifre, punct, cratimă și underscore. În lipsa unei valori valide serviciul generează un UUID. Gateway transmite ID-ul către serviciul apelat. Folosește ID-ul din antetul răspunsului pentru diagnostic.

## Teste

Testele de integrare JPA folosesc H2 temporar și ascultători RabbitMQ dezactivați. Testele gateway folosesc porturi temporare pe loopback. Testele Payment folosesc date locale de test, fără tranzacții Stripe.
