import io
import time
import zstandard as zstd
from config import paths as layout

# --- CONFIGURARE ---
INPUT_FILE = str(layout.DATA / "raw/lichess_2500plus.pgn.zst")             # Pune numele exact al arhivei tale 2500+
OUTPUT_FILE = str(layout.DATA / "raw/lichess_2500plus_no_bullet.pgn.zst")  # Arhiva curățată (fără Bullet)
MIN_BASE_SECONDS = 180                              # 180s = 3 minute (elimină tot ce e Bullet/Ultrabullet)
# -------------------

def is_valid_time_control(tc_line: str, min_seconds: int) -> bool:
    """
    Verifică dacă antetul [TimeControl "base+inc"] are timpul de bază >= min_seconds.
    """
    try:
        # Extrage valoarea dintre ghilimele, ex: "180+0" sau "60+1"
        tc_val = tc_line.split('"')[1]
        if tc_val == "-" or "+" not in tc_val:
            return False  # Ignoră partidele fără timp (Correspondence) sau format invalid
        base_time = int(tc_val.split("+")[0])
        return base_time >= min_seconds
    except (ValueError, IndexError):
        return False

def filter_no_bullet(input_path: str, output_path: str, min_seconds: int):
    start_time = time.time()
    total_games = 0
    kept_games = 0

    dctx = zstd.ZstdDecompressor()
    cctx = zstd.ZstdCompressor(level=3, threads=-1)

    with open(input_path, "rb") as f_in, open(output_path, "wb") as f_out:
        with dctx.stream_reader(f_in) as reader, cctx.stream_writer(f_out) as writer:
            text_in = io.TextIOWrapper(reader, encoding="utf-8", errors="replace")
            text_out = io.TextIOWrapper(writer, encoding="utf-8")

            game_lines = []
            valid_tc = False
            in_moves = False

            for line in text_in:
                if line.startswith("[Event ") and in_moves:
                    total_games += 1
                    if valid_tc:
                        text_out.writelines(game_lines)
                        kept_games += 1

                    if total_games % 200_000 == 0:
                        elapsed = time.time() - start_time
                        print(f"Procesate: {total_games:,} | Păstrate (Blitz/Rapid+): {kept_games:,} | Timp: {elapsed:.1f}s")

                    game_lines = []
                    valid_tc = False
                    in_moves = False

                game_lines.append(line)

                if line.startswith("[TimeControl "):
                    valid_tc = is_valid_time_control(line, min_seconds)
                elif not line.startswith("[") and line.strip():
                    in_moves = True

            # Procesăm ultima partidă
            if game_lines:
                total_games += 1
                if valid_tc:
                    text_out.writelines(game_lines)
                    kept_games += 1

            text_out.flush()

    elapsed = time.time() - start_time
    print("-" * 55)
    print(f"GATA în {elapsed:.1f} secunde!")
    print(f"Total partide citite: {total_games:,}")
    print(f"Partide păstrate (>= {min_seconds}s bază): {kept_games:,}")

if __name__ == "__main__":
    filter_no_bullet(INPUT_FILE, OUTPUT_FILE, MIN_BASE_SECONDS)
