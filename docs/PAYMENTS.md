# Premium și plăți de test

Pagina `/premium` funcționează fără Stripe. Poți previzualiza Amethyst și Midnight. Temele devin selectabile în Play după confirmarea abonamentului de test. Funcțiile existente rămân gratuite. Serviciul nu modifică rolurile administrative.

## Configurare ulterioară

În `.env` lângă docker-compose.yaml, setează valorile din același mediu de test Stripe.

```dotenv
STRIPE_SECRET_KEY=sk_test_...
STRIPE_WEBHOOK_SECRET=whsec_...
STRIPE_PREMIUM_PRICE_ID=price_...
PAYMENT_RETURN_URL=http://localhost:3000/premium
```

Alege un preț recurent pentru Premium. Prețul, moneda și intervalul se configurează în Stripe. Pentru LAN înlocuiește localhost cu adresa serverului. Activează Customer Portal pentru administrare și anulare. Variabila separată STRIPE_PRICE_ID este opțională și rezervată checkout-ului vechi pentru plăți unice.

Pentru test local rulează `stripe listen --forward-to http://localhost:8080/api/payments/webhook`. Copiază secretul listenerului în STRIPE_WEBHOOK_SECRET și rulează `docker compose up -d --force-recreate payment-be`. Pentru un endpoint public configurează semnătura acelui endpoint. Abonează-l la customer.subscription.created, customer.subscription.updated și customer.subscription.deleted. Vezi [webhook-urile pentru abonamente](https://docs.stripe.com/billing/subscriptions/webhooks).

## Flux

- GET /api/payments/status raportează configurarea locală. Nu validează cheia la Stripe.
- POST /api/payments/subscribe folosește contul autentificat și refolosește tentativa de checkout timp de 24 de ore. Reîncearcă aceeași sesiune după anulare.
- Webhook-ul verifică semnătura și reîncarcă abonamentul de la Stripe. Verifică prețul, contul și tentativa. Actualizarea și înregistrarea ID-ului de eveniment sunt atomice.
- GET /api/payments/me întoarce starea abonamentului. Doar stările active și trialing cu perioadă validă permit GET /api/payments/themes. Redirecționarea browserului nu acordă acces.
- POST /api/payments/portal deschide portalul clientului asociat. Anularea la termen păstrează accesul până la expirare.
- Volumul payment_data păstrează starea și evenimentele în H2. Rulează o singură instanță payment-be. Păstrează volumul la redeploy.

Cheile live sunt respinse. Înainte de lansare verifică fluxul integral în sandbox, inclusiv reînnoire, plată eșuată și anulare. Separă datele de test de cele live.

## Maven

POM-ul din rădăcină agregă serviciile. `parent/pom.xml` declară dependențele moștenite de toate serviciile, iar `dependencyManagement` stabilește versiunea Stripe folosită doar de payment-be.
Docker Compose furnizează directorul parent ca un context de build numit `shared-parent`.
Pentru build separat cu Docker BuildKit, din rădăcină rulează `docker build --build-context shared-parent=./parent --build-context shared-common=./common ./payment-be`.

```bash
mvn clean package -DskipTests
mvn -pl payment-be -am test
```
