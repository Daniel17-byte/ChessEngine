# Miguel V2 — verificarea pozițiilor din 17 decembrie

CPU, 2 fire PyTorch, adâncime 5, buget de 700 ms. Stockfish la adâncime 16 evaluează separat candidații fiecărei rulări din perspectiva jucătorului la mutare. Scorurile sunt în centipioni sau mat (#). Setul a fost folosit la ajustări și nu estimează Elo.

| Partidă | Semimutare | Jucată | Referință | Înainte | Scor | După | Scor |
|---|---:|---|---|---|---:|---|---:|
| [7yb6QmdJ](https://lichess.org/7yb6QmdJ#33) | 34 | c6b4 | f6h5 | g4h3 | +260 | g4h3 | +260 |
| [W7RBtJH0](https://lichess.org/W7RBtJH0#124) | 125 | c4e4 | g2g3 | c4e4 | +3 | g2g3 | +310 |
| [yb1mO2AA](https://lichess.org/yb1mO2AA#16) | 17 | c3b5 | b3c4 | b3c4 | +259 | b3c4 | +259 |
| [p0qK1H1Y](https://lichess.org/p0qK1H1Y#32) | 33 | e5c4 | h5f7 | e5c4 | -158 | h5f7 | +462 |
| [bcIw50Mh](https://lichess.org/bcIw50Mh#39) | 40 | f8f4 | h5c5 | h5e5 | +297 | h5e5 | +297 |
| [3lodPelA](https://lichess.org/3lodPelA#65) | 66 | d3e4 | d3b1 | d3b1 | +279 | d3b1 | +279 |
| [AmZSRFBk](https://lichess.org/AmZSRFBk#99) | 100 | c5b6 | d8d3 | c5b6 | 0 | c5b6 | 0 |
| [GpqlsYSx](https://lichess.org/GpqlsYSx#86) | 87 | h5h6 | b7g7 | b2d4 | +497 | b2d4 | +497 |
| [xTlwSHXG](https://lichess.org/xTlwSHXG#158) | 159 | g7g6 | g5h7 | g5h7 | +427 | g5h7 | +427 |
| [xxFMxUQr](https://lichess.org/xxFMxUQr#80) | 81 | b8b7 | g3h4 | f2g2 | +1 | b8b7 | +13 |
| [Vfrs1F9k](https://lichess.org/Vfrs1F9k#70) | 71 | g5g6 | h1h4 | a6c4 | -389 | h1h4 | +269 |
| [dztn2nNN](https://lichess.org/dztn2nNN#44) | 45 | b5b8 | a1d1 | a1d1 | +524 | a1d1 | +524 |
| [fDadXWHr](https://lichess.org/fDadXWHr#47) | 48 | f8g7 | c3c2 | c3c2 | +445 | c3c2 | +445 |
| [mvzdVpHH](https://lichess.org/mvzdVpHH#52) | 53 | e4e5 | d5c6 | e4d4 | +515 | e4a4 | +452 |
| [dkqUq8Sm](https://lichess.org/dkqUq8Sm#73) | 74 | g8g5 | f2f4 | g8h8 | +662 | g8h8 | +662 |
| [B7nGcqys](https://lichess.org/B7nGcqys#110) | 111 | c7b7 | e7e8q | c7b7 | 0 | e7e8r | +492 |
| [GOHFzPZY](https://lichess.org/GOHFzPZY#79) | 80 | h8e8 | h8h2 | d8e8 | +540 | d8d2 | +449 |
| [YmabKcSC](https://lichess.org/YmabKcSC#58) | 59 | e7f6 | g1g2 | h6g5 | +174 | g1g2 | +360 |
| [XnyAYlDE](https://lichess.org/XnyAYlDE#65) | 66 | d6g3 | f8b8 | d6g3 | 0 | d6g3 | 0 |
| [NbaDUGcZ](https://lichess.org/NbaDUGcZ#99) | 100 | g3f3 | f8g7 | f8g7 | #+2 | f8g7 | #+2 |
| [NbaDUGcZ](https://lichess.org/NbaDUGcZ#103) | 104 | f8d6 | e4f6 | f2f3 | +1129 | f2f3 | +1129 |
| [BeXbg4yn](https://lichess.org/BeXbg4yn#12) | 13 | g2g3 | d1f3 | d1f3 | +405 | d1f3 | +405 |
| [c8oOUMSY](https://lichess.org/c8oOUMSY#142) | 143 | g6f4 | g5f6 | g6e7 | #+9 | g6e7 | #+9 |
| [zkqTKRYg](https://lichess.org/zkqTKRYg#22) | 23 | b5a4 | c4c5 | b5c6 | -1 | c4c5 | +274 |
| [5dl32QfO](https://lichess.org/5dl32QfO#103) | 104 | f5f4 | f5e4 | g4e5 | +496 | g4e5 | +496 |
| [UPA8Eggl](https://lichess.org/UPA8Eggl#86) | 87 | b8b1 | b8h8 | b8h8 | #+5 | b8h8 | #+5 |
| [JLb7oKv5](https://lichess.org/JLb7oKv5#100) | 101 | b5b6 | e2b2 | e2e6 | +567 | e2e6 | +567 |
| [J8EOYCPE](https://lichess.org/J8EOYCPE#93) | 94 | h2a2 | c8d7 | c8b7 | +287 | c8b7 | +287 |
| [71UPsfY9](https://lichess.org/71UPsfY9#81) | 82 | d8e8 | d8c8 | d8c8 | +767 | f6d7 | +795 |
