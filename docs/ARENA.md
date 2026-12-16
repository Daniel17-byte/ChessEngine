# Arenă și progres

În pagina `/progress`, alege ritmul, caută un jucător și trimite invitația.
Ambele conturi trebuie să fi deschis dashboardul sau arena pentru a apărea în listă.
Profilul public include numele, identificatorul public, statisticile și istoricul ratingului.
Prieteniile, invitațiile și tabla cotată apar doar participanților autentificați.

## Reguli

- Bullet 1+0, Blitz 5+0, Rapid 15+0 și Classical 60+0 au clasamente independente.
- O invitație expiră după 5 minute. La acceptare, serverul atribuie culorile aleatoriu și pornește ceasul albului. Închiderea paginii nu suspendă ceasul. Expirările se înregistrează la următoarea cerere către arenă.
- Glicko-2 pornește de la 1500, RD 350, volatilitate 0,06 și tau 0,5. Fiecare rezultat încheie o perioadă. Nu se aplică perioade suplimentare de inactivitate. Formula și exemplul numeric sunt în [documentul lui Mark Glickman](https://www.glicko.net/glicko/glicko2.pdf).
- Pentru puzzle-uri, ratingul din CSV reprezintă adversarul cu RD fix 80. Prima eroare sau primul indiciu contează ca înfrângere. Rezolvarea integrală fără ajutor este victorie. Cheia unică per cont și PuzzleId exclude repetările. Abandonarea fără răspuns nu afectează scorul.
- Jocurile libere, conturile guest și jocurile AI nu intră în rating. Clasamentul istoric după victorii rămâne separat.

## Instalare

Cheia locală `.progress-key` este exclusă din Git. Într-o clonă nouă, din directorul cu docker-compose.yaml, genereaz-o o singură dată.

```sh
(umask 077; test -e .progress-key || openssl rand -hex 32 > .progress-key)
docker compose up -d --build
```

Gateway-ul verifică sesiunea la users-be și semnează identitatea. AI Engine nu primește cookie-urile contului.
În afara Docker, setează CHESS_PROGRESS_KEY la aceeași cale absolută a fișierului pentru ambele servicii.
Datele persistă în volumul chess_progress, în /progress/ratings.db. Pentru backup folosește API-ul SQLite de backup. Nu șterge volumul la redeploy.
