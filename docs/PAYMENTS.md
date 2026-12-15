# Payment BE și Stripe Checkout

Serviciul acceptă doar plăți unice de test. Prețul vine din Stripe, dintr-un Price de tip one-time. Clientul nu trimite suma, valuta sau URL-urile de redirecționare.

## Configurare

În fișierul local `.env` de lângă `docker-compose.yaml`, completează variabilele de mai jos. Nu comite cheile în Git.

```dotenv
STRIPE_SECRET_KEY=
STRIPE_WEBHOOK_SECRET=
STRIPE_PRICE_ID=
PAYMENT_RETURN_URL=http://localhost:3000/
```

- Folosește o cheie secretă `sk_test_...` și un `price_...` din același mediu de test.
- Pentru test local rulează `stripe listen --forward-to http://localhost:8080/api/payments/webhook` și folosește valoarea `whsec_...` afișată de Stripe CLI. Pentru un endpoint public folosește secretul asociat acelui endpoint.
- Setează URL-ul UI accesibil din browser, fără query sau fragment. Pentru acces din LAN folosește adresa serverului în rețea.
- La rularea directă cu Java, exportă variabilele în mediul procesului. Compose citește fișierul `.env`.

Din rădăcina proiectului, cu Docker pornit, rulează `docker compose up -d --build payment-be gateway-api`. După modificarea cheilor recreează serviciul cu `docker compose up -d --force-recreate payment-be`.

## Test prin gateway

Checkout necesită o sesiune validă. Folosește [fluxul de autentificare](AUTH.md) pentru a configura fișierul temporar CHESS_COOKIE_JAR. Referința clientului în Stripe este UUID-ul contului verificat pe server. Webhook-ul Stripe rămâne independent de autentificarea utilizatorilor.

```bash
curl http://localhost:8080/api/payments/status
attempt=$(uuidgen)
curl -b "$CHESS_COOKIE_JAR" -H "X-Chess-Request: 1" -X POST http://localhost:8080/api/payments/checkout \
  -H "Idempotency-Key: $attempt"
```

Păstrează același UUID când reîncerci aceeași cerere. Pentru o achiziție nouă generează alt UUID.
Deschide URL-ul primit în răspuns. Stripe redirecționează spre URL-ul configurat cu `checkout=success&session_id=...` sau `checkout=cancel`.
Câmpul `configured` verifică doar configurația locală. Cheile sunt validate de Stripe la utilizare.

## Limite

Webhook-ul verifică semnătura corpului original și înregistrează tipul și ID-ul evenimentului de test.
Nu există încă asocierea cu utilizatorul, evidența persistentă a comenzilor, procesarea unică a evenimentelor sau acordarea de beneficii. Redirecționarea browserului nu confirmă încasarea.
Înainte de activarea plăților reale trebuie definite produsul, autorizarea, stocarea tranzacțiilor și acordarea beneficiilor după verificarea plății.

## Maven

POM-ul din rădăcină agregă serviciile. `parent/pom.xml` declară dependențele moștenite de toate serviciile, iar `dependencyManagement` stabilește versiunea Stripe folosită doar de payment-be.
Docker Compose furnizează directorul parent ca un context de build numit `shared-parent`.
Pentru build separat cu Docker BuildKit, din rădăcină rulează `docker build --build-context shared-parent=./parent --build-context shared-common=./common ./payment-be`.

```bash
mvn clean package -DskipTests
mvn -pl payment-be -am test
```
