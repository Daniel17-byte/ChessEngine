# Verificare defensivă a aplicației ChessEngine

Verificare locală a codului și a configurației Docker. Rezultatele se aplică rutelor examinate. Nu am testat infrastructură cloud sau instanțe publice.

| Punct | Ce s-a verificat sau modificat | Limite și acțiuni operaționale |
|---|---|---|
| 1 SQL injection | PremiumStore folosește parametri. În progress.py valorile sunt parametrizate și coloanele pentru ceas provin din logica internă. | Păstrați selecția coloanei pe server. |
| 2 XSS | Randare React în UI, fără utilizări identificate ale dangerouslySetInnerHTML. Nginx interzice obiectele și încadrarea în iframe, limitează base și form-action. | Politica nu limitează scripturile inline. O politică script-src cu nonce necesită integrare Next.js și teste în browser. |
| 3 CSRF | Cookie-uri Strict, antet X-Chess-Request la operațiile de cont, control Origin și Sec-Fetch-Site în AI. | Webhook-ul Stripe are autentificare separată. |
| 4 SSRF | Gateway cu destinații din configurație, rute ambigue respinse, antete de proxy filtrate. | Protejați configurația și accesul direct la porturile interne. |
| 5 CORS | Eliminată originea universală cu credențiale din Flask. Gateway permite antete explicite. | Accesați UI și API pe aceeași origine. |
| 6 Execuție de cod | Încărcarea modelelor de producție folosește weights_only. Rutele de antrenare necesită sesiune admin. | Nu încărcați checkpoint-uri neautorizate. Containerul AI folosește încă utilizatorul root în container. |
| 7 Prompt injection | Motorul analizat consumă poziții de șah. Nu am identificat un agent LLM cu unelte. | Reevaluați dacă se adaugă un asistent conversațional. |
| 8 Sesiuni | Gateway separă cookie-urile de admin, access și refresh. Socket.IO primește doar cookie-ul admin prin Nginx. | În producție folosiți TLS și CHESS_SECURE_COOKIES=1. Configurația LAN implicită folosește HTTP. |
| 9 Chei expuse | .env scos din index și păstrat local. Bootstrap generează secrete pentru instalări noi. | Rotiți parolele MySQL și RabbitMQ sincronizat cu volumele existente. Scoaterea din index nu șterge istoricul. |
| 10 Endpointuri | Login admin limitat la nivel de proxy și gateway. Observarea live și jocul guest rămân publice. | Monitorizați consumul de resurse al jocurilor publice. |
| 11 Mass assignment | Intrările de cont folosesc DTO-uri. Culoarea din matchmaking este derivată pe server. | Nu legați direct cererile HTTP de entitățile persistente. |
| 12 Webhook | PaymentController folosește Webhook.constructEvent pe corpul original. | Fără plată sau webhook live. Configurați secretele Stripe separat. |
| 13 Bucket-uri | Nu am identificat stocare publică de obiecte în Compose. | Permisiunile conturilor cloud externe nu au fost verificate. |
| 14 Validare | Flask limitează corpul la 1 MiB și respinge corpurile invalide, listele și identificatorii nescalari. | Validarea câmpurilor specifice rămâne în fiecare handler. |
| 15 Upload | Nu am identificat upload HTTP de fișiere în API-ul AI. Seturile de date sunt montate read-only în Compose. | Restricționați cine scrie în directoarele gazdă. |
| 16 Permisiuni AI | AI primește identități semnate pentru progres, fără cookie-uri de cont. | Antrenarea și inferența încă împart procesul de administrare și volumele. |
| 17 Privilegii | Locurile PvP sunt confirmate prin HMAC cu valabilitate 30 s. Reînscrierea peste un loc ocupat și resetarea PvP sunt restricționate. | Păstrați ceasurile sincronizate. |
| 18 Autentificare | Mutările PvP necesită tokenul privat al locului. API-ul de meciuri ascunde identificatorii guest. | Identitatea guest este încă un secret local. Nu publicați loguri sau capturi cu identificatori vechi. |

## Pornire și migrare

Pentru o instalare nouă rulați `sh deploy/bootstrap.sh` și apoi `docker compose up -d --build`. Pentru o instalare existentă păstrați cheia de codificare a parolelor și valorile configurate pentru baze. Verificați că .env conține configurația necesară înainte de rebuild. Bootstrap nu completează un fișier existent.

Actualizați împreună UI, matchmaking, gateway și AI. Pentru rulare fără Docker setați CHESS_PROGRESS_KEY în cele trei servicii backend la aceeași cale absolută către .progress-key. Nu transmiteți fișierul în browser. Clientul cere POST /api/matches/{id}/seat și trimite ticket la start_new_game. Tokenul de loc este returnat în chatToken la prima înscriere și păstrat în sessionStorage. O partidă veche fără token în acel tab poate necesita o partidă nouă.

Referință pentru protecția cererilor din browser în [ghidul OWASP CSRF](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html).
