# Monitorizare și scalare locală

Rulează comenzile din directorul cu `docker-compose.yaml`. Folosește Docker Compose v2 cu suport pentru `!reset` și contexte de build suplimentare. Configurația a fost verificată cu Compose 2.30.3. Fișierele .env, configurațiile locale Java și cheia de administrare AI rămân cele ale instalării existente.

## Pornire

```bash
./deploy/monitoring/compose.sh up -d --build
./deploy/monitoring/compose.sh ps
```

Scriptul generează o parolă aleatorie la prima utilizare. Pentru [Grafana](http://127.0.0.1:3001) folosește contul `admin`. Citește parola numai pe laptopul pe care rulează Docker.

```bash
cat deploy/monitoring/.grafana-password
```

Fișierul este exclus din Git. Grafana salvează parola inițială în volumul său, deci modificarea fișierului ulterior nu resetează contul. [Prometheus](http://127.0.0.1:9090/targets) și Grafana ascultă pe loopback. Porturile se pot modifica prin `CHESS_PROMETHEUS_PORT` și `CHESS_GRAFANA_PORT`. Metricile sunt colectate la 15 secunde. Istoricul are limite de șapte zile și 2 GB. Volumele se păstrează la `down`.

## Replici

Pentru a porni direct cu două instanțe UI și două de gateway folosește comanda următoare în locul celei de mai sus.

```bash
./deploy/monitoring/compose.sh --scale up -d --build
```

Pentru a modifica numărul de instanțe fără să reconstruiești imaginile în modul scalat:

```bash
CHESS_GATEWAY_REPLICAS=3 CHESS_UI_REPLICAS=2 ./deploy/monitoring/compose.sh --scale up -d --no-deps gateway-api chess-web-ui
```

Nginx distribuie cererile după numărul de conexiuni active. Actualizarea DNS poate dura câteva secunde, iar actualizarea panourilor poate necesita mai multe colectări. Nu există autoscalare. Limita comună de autentificare este aplicată la Nginx în plus față de cea locală din fiecare gateway. În modul scalat Nginx preia portul local 8080. [Swagger](http://127.0.0.1:8080/swagger-ui/index.html) rămâne disponibil pe aceeași adresă.

AI Engine păstrează tabla și sesiunile în proces. Matchmaking păstrează coada în memorie. Nu crește numărul de replici pentru aceste două servicii până la externalizarea stării. Pe un laptop începe cu o singură instanță. Replicile suplimentare ocupă RAM și concurează cu inferența pentru CPU.

## Ce urmărești

- **AI**. Compară timpul de calcul cu latența HTTP din motor. p95 reprezintă timpul sub care se încadrează aproximativ 95% dintre observații. Latența HTTP a motorului include așteptarea pe server, fără timpul de afișare în browser. Valorile sunt separate pe model și strategie pentru mutările din API-ul de joc. Boții Lichess și antrenările CLI independente nu sunt incluși.
- **Disponibilitate**. Blackbox verifică Nginx, pagina de joc, motorul Python și readiness pentru serviciile Java. Actuator servește metricile pe portul intern 9091. Prometheus descoperă fiecare replică Java prin DNS. Serviciile neschimbate pot rămâne fără date până la primele cereri.
- **Resurse**. CPU este calculat pentru fiecare proces, cu 100% pentru un nucleu. Memoria reprezintă heap pentru Java și RSS pentru Python. Panourile SQL folosesc HikariCP.
- **Alerte**. Vezi [regulile Prometheus](http://127.0.0.1:9090/alerts). Sunt configurate indisponibilitatea, lipsa metricilor, erorile 5xx peste 5%, p95 AI peste 10 secunde și așteptarea conexiunilor SQL. Nu se trimit notificări externe. Pragurile și timpul de confirmare sunt în `deploy/monitoring/rules.yml`.

## Oprire și schimbare de mod

Folosește aceleași fișiere la pornire și oprire. La trecerea între modul simplu și cel scalat oprește întâi configurația activă pentru a elibera portul 8080. Oprirea întrerupe partidele din memorie, deci alege un moment fără partide sau joburi active.

```bash
# Dacă ai pornit cu --scale
./deploy/monitoring/compose.sh --scale down
# Dacă ai pornit doar monitorizarea
./deploy/monitoring/compose.sh down
# Pornire obișnuită, fără Prometheus și Grafana
docker compose up -d --build
```

## Validare

```bash
./deploy/monitoring/compose.sh --scale config -q
docker run --rm --entrypoint promtool -v "$PWD/deploy/monitoring:/etc/prometheus:ro" -w /etc/prometheus prom/prometheus:v3.5.1 test rules rules.test.yml
```
