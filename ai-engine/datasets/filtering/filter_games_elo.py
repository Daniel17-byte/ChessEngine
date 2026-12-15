import io
import time
import zstandard as zstd
from config import paths as layout

# --- CONFIGURARE ---
INPUT_FILE = str(layout.DATA / "raw/lichess_2400plus.pgn.zst")          # Pune aici numele exact al fișierului tău
OUTPUT_FILE = str(layout.DATA / "raw/lichess_2500plus.pgn.zst")   # Fișierul nou rezultat (comprimat)
MIN_ELO = 2500
# -------------------

def filter_pgn_zst(input_path: str, output_path: str, min_elo: int):
    start_time = time.time()
    total_games = 0
    kept_games = 0

    dctx = zstd.ZstdDecompressor()
    # Nivelul 3 de compresie este echilibrul ideal între viteză și dimensiune
    cctx = zstd.ZstdCompressor(level=3, threads=-1)

    with open(input_path, "rb") as f_in, open(output_path, "wb") as f_out:
        with dctx.stream_reader(f_in) as reader, cctx.stream_writer(f_out) as writer:
            text_in = io.TextIOWrapper(reader, encoding="utf-8", errors="replace")
            text_out = io.TextIOWrapper(writer, encoding="utf-8")

            game_lines = []
            white_elo = None
            black_elo = None
            in_moves = False

            for line in text_in:
                # Detectăm începutul unei partide noi după ce am trecut de mutările celei anterioare
                if line.startswith("[Event ") and in_moves:
                    total_games += 1
                    if white_elo is not None and black_elo is not None:
                        if white_elo >= min_elo and black_elo >= min_elo:
                            text_out.writelines(game_lines)
                            kept_games += 1

                    if total_games % 250_000 == 0:
                        elapsed = time.time() - start_time
                        print(f"Procesate: {total_games:,} | Păstrate: {kept_games:,} | Timp: {elapsed:.1f}s")

                    # Resetăm starea pentru noua partidă
                    game_lines = []
                    white_elo = None
                    black_elo = None
                    in_moves = False

                game_lines.append(line)

                # Extragem rating-urile direct din liniile de antet
                if line.startswith("[WhiteElo "):
                    try:
                        white_elo = int(line.split('"')[1])
                    except (ValueError, IndexError):
                        white_elo = None
                elif line.startswith("[BlackElo "):
                    try:
                        black_elo = int(line.split('"')[1])
                    except (ValueError, IndexError):
                        black_elo = None
                elif not line.startswith("[") and line.strip():
                    # Am ajuns la textul cu mutările partidei
                    in_moves = True

            # Procesăm și ultima partidă din fișier
            if game_lines:
                total_games += 1
                if white_elo is not None and black_elo is not None:
                    if white_elo >= min_elo and black_elo >= min_elo:
                        text_out.writelines(game_lines)
                        kept_games += 1

            text_out.flush()

    elapsed = time.time() - start_time
    print("-" * 50)
    print(f"GATA în {elapsed / 60:.2f} minute!")
    print(f"Total partide citite: {total_games:,}")
    print(f"Partide păstrate (>= {min_elo} Elo): {kept_games:,}")

if __name__ == "__main__":
    filter_pgn_zst(INPUT_FILE, OUTPUT_FILE, MIN_ELO)
