#!/usr/bin/env python3
"""
Registru unificat pentru toți boții disponibili pe sistem:
- Modelele proprii PyTorch (DaniBot, Norisor, Norisor V2, Miguel V2, Ultron)
- Maia 1900 (stil uman) prin lc0
- Rodent IV (Tal, Karpov, Fischer, Amateur) & Patricia (Ultra-Agresiv)
- Stockfish 17.1 & Leela Chess Zero (Boss Final)
"""
from config import paths as layout

import shutil
from pathlib import Path
import chess
import chess.engine

from core.chess_ai import ChessAI
from models.chess_net import load_chessnet_auto
from search.mate_search import DEFAULT_DEPTH
from integrations.stockfish.stockfish_path import stockfish_path
from integrations.stockfish.stockfish_strength import configure_elo

ROOT = layout.PRODUCTION

LC0_BIN = shutil.which("lc0") or "/opt/homebrew/bin/lc0"
LC0_DEFAULT_WEIGHTS = "/opt/homebrew/Cellar/lc0/0.32.1/libexec/42850.pb.gz"
SF_BIN = stockfish_path()
RODENT_BIN = layout.ENGINES / "rodent"
RODENT_PERS_DIR = layout.ENGINES / "rodent-iv" / "personalities"

def find_patricia_bin() -> Path:
    for candidate in (
            layout.ENGINES / "patricia" / "engine" / "patricia",
            layout.ENGINES / "patricia" / "engine" / "Patricia",
            layout.ENGINES / "patricia" / "engine" / "build" / "patricia",
            layout.ENGINES / "patricia" / "engine" / "build" / "Patricia",
            layout.ENGINES / "patricia" / "patricia",
    ):
        if candidate.is_file():
            return candidate
    return layout.ENGINES / "patricia" / "engine" / "patricia"

PATRICIA_BIN = find_patricia_bin()

BOT_ROSTER = {
    # 1. Boți proprii (PyTorch)
    "danibot_rookie": {
        "name": "DaniBot Rookie",
        "elo": 1410,
        "style": "Începător rapid (4 blocuri, 0-ply)",
        "type": "pytorch",
        "model_path": ROOT / "danibot.pth",
        "strategy": "model",
        "simulations": 1,
        "depth": 1,
        "c_puct": 0.75,
    },
    "norisor": {
        "name": "Norisor",
        "elo": 1995,
        "style": "Agresiv și rapid (4 blocuri + SF)",
        "type": "pytorch",
        "model_path": ROOT / "norisor.pth",
        "strategy": "mcts",
        "simulations": 150,
        "depth": 3,
        "c_puct": 0.75,
    },
    "norisor_v2": {
        "name": "Norisor V2",
        "elo": 2050,
        "style": "Pozițional solid (8 blocuri + SE)",
        "type": "pytorch",
        "model_path": ROOT / "norisorV2_best.pth",
        "strategy": "mcts",
        "simulations": 200,
        "depth": 3,
        "c_puct": 0.75,
    },
    "miguel_instant": {
        "name": "Miguel V2 Blitz (0-ply)",
        "elo": 1850,
        "style": "Instant (<5ms, intuiție pură + mat în 3)",
        "type": "pytorch",
        "model_path": ROOT / "miguelV2_best.pth",
        "strategy": "model",
        "simulations": 1,
        "depth": 5,
        "c_puct": 0.75,
    },
    "miguel_v2": {
        "name": "Miguel V2 Master",
        "elo": 2375,
        "style": "Echilibrat, antrenat pe 66,8M poziții SF8",
        "type": "pytorch",
        "model_path": ROOT / "miguelV2_best.pth",
        "strategy": "mcts",
        "simulations": 300,
        "depth": 5,
        "c_puct": 0.75,
    },
    "ultron": {
        "name": "Ultron (81M + Puzzles)",
        "elo": 2480,
        "style": "Tactician neîndurător + închideri letale",
        "type": "pytorch",
        "model_path": ROOT / "ultron_best.pth",
        "strategy": "mcts",
        "simulations": 400,
        "depth": 5,
        "c_puct": 0.75,
    },

    # 2. Stil uman (Maia 1900 prin lc0)
    "maia_1900": {
        "name": "Maia 1900 (Stil Uman)",
        "elo": 1900,
        "style": "Joacă exact ca un om de 1900 Elo",
        "type": "lc0",
        "bin": LC0_BIN,
        "weights": layout.MODELS / "external/maia-1900.pb.gz",
        "nodes": 1,
    },

    # 3. Rodent IV (Personalități istorice) & Patricia (Ultra-Agresiv)
    "rodent_amateur": {
        "name": "Rodent IV (Amateur 1500)",
        "elo": 1500,
        "style": "Jucător amator de club (personalitate calibrată)",
        "type": "uci",
        "bin": RODENT_BIN,
        "options": {"Personality": "Amateur"},
        "move_time": 0.1,
    },
    "rodent_karpov": {
        "name": "Rodent IV (Stil Anatoly Karpov)",
        "elo": 2200,
        "style": "Joc pozițional sufocant și profilaxie (Karpov)",
        "type": "uci",
        "bin": RODENT_BIN,
        "options": {"Personality": "Karpov"},
        "move_time": 0.15,
    },
    "rodent_tal": {
        "name": "Rodent IV (Stil Mikhail Tal)",
        "elo": 2250,
        "style": "Sacrificii creative și atacuri la rege (Tal)",
        "type": "uci",
        "bin": RODENT_BIN,
        "options": {"Personality": "Tal"},
        "move_time": 0.15,
    },
    "rodent_fischer": {
        "name": "Rodent IV (Stil Bobby Fischer)",
        "elo": 2300,
        "style": "Claritate tactică și precizie în finaluri (Fischer)",
        "type": "uci",
        "bin": RODENT_BIN,
        "options": {"Personality": "Fischer"},
        "move_time": 0.15,
    },
    "patricia_aggressive": {
        "name": "Patricia (Ultra-Agresiv)",
        "elo": 2350,
        "style": "Atacuri directe la rege și sacrificii constante",
        "type": "uci",
        "bin": PATRICIA_BIN,
        "move_time": 0.15,
    },

    # 4. Stockfish calibrat & Leela Boss Final
    "stockfish_1600": {
        "name": "Stockfish 1600",
        "elo": 1600,
        "style": "Motor clasic calibrat la 1600 Elo",
        "type": "stockfish",
        "bin": SF_BIN,
        "uci_elo": 1600,
        "move_time": 0.1,
    },
    "stockfish_2200": {
        "name": "Stockfish 2200",
        "elo": 2200,
        "style": "Motor clasic calibrat la 2200 Elo",
        "type": "stockfish",
        "bin": SF_BIN,
        "uci_elo": 2200,
        "move_time": 0.1,
    },
    "leela_boss": {
        "name": "Leela Chess Zero (Boss Final)",
        "elo": 3100,
        "style": "Rețea neuronală de Campionat Mondial",
        "type": "lc0",
        "bin": LC0_BIN,
        "weights": Path(LC0_DEFAULT_WEIGHTS),
        "nodes": 150,
    },
}

_PYTORCH_CACHE: dict[str, ChessAI] = {}
_UCI_CACHE: dict[str, chess.engine.SimpleEngine] = {}


def list_available_bots() -> list[dict]:
    """Returnează lista boților disponibili efectiv pe disc (ordonați după Elo)."""
    available = []
    for bot_id, cfg in BOT_ROSTER.items():
        if cfg["type"] == "pytorch" and not Path(cfg["model_path"]).is_file():
            continue
        if cfg["type"] == "lc0" and (not Path(cfg["bin"]).exists() or not Path(cfg["weights"]).is_file()):
            continue
        if cfg["type"] == "uci" and (not cfg["bin"] or not Path(cfg["bin"]).exists()):
            continue
        if cfg["type"] == "stockfish" and (not cfg["bin"] or not Path(cfg["bin"]).exists()):
            continue
        available.append({
            "id": bot_id,
            "name": cfg["name"],
            "elo": cfg["elo"],
            "style": cfg["style"],
        })
    return sorted(available, key=lambda x: x["elo"])


def get_bot_move(bot_id: str, board: chess.Board, *, game=None) -> chess.Move:
    """Calculează următoarea mutare pentru oricare bot din BOT_ROSTER."""
    if bot_id not in BOT_ROSTER:
        raise KeyError(f"Bot necunoscut: {bot_id}")
    cfg = BOT_ROSTER[bot_id]

    if cfg["type"] == "pytorch":
        key = bot_id
        if key not in _PYTORCH_CACHE:
            ai = ChessAI(default_strategy=cfg["strategy"], load_model_from_disk=False)
            ai.model = load_chessnet_auto(cfg["model_path"], len(ai.idx_to_move), ai.device)
            ai.model.eval()
            ai.mcts.model = ai.model
            ai.mcts.c_puct = cfg.get("c_puct", 0.75)
            ai.mcts.draw_on_threefold = True
            ai.mcts.batch_size = cfg.get("batch_size", 16)
            ai.epsilon = 0.0
            _PYTORCH_CACHE[key] = ai
        ai = _PYTORCH_CACHE[key]
        ai.is_white = board.turn
        ai.board = board
        if cfg["strategy"] == "mcts":
            return ai.mcts.search(
                board,
                simulations=cfg["simulations"],
                add_noise=False,
                mate_depth=cfg.get("depth", DEFAULT_DEPTH),
            )
        return ai.get_best_move_from_model(board, top_n=1, depth=cfg.get("depth", 1))

    if cfg["type"] == "lc0":
        cache_key = f"lc0::{cfg['weights']}"
        if cache_key not in _UCI_CACHE:
            eng = chess.engine.SimpleEngine.popen_uci(str(cfg["bin"]), timeout=15)
            options = {"WeightsFile": str(cfg["weights"])}
            backend = eng.options.get("Backend")
            if backend and "blas" in backend.var:
                options["Backend"] = "blas"
            eng.configure(options)
            _UCI_CACHE[cache_key] = eng
        eng = _UCI_CACHE[cache_key]
        return eng.play(board, chess.engine.Limit(nodes=cfg["nodes"]), game=game).move

    if cfg["type"] == "uci":
        cache_key = f"uci::{bot_id}"
        if cache_key not in _UCI_CACHE:
            eng = chess.engine.SimpleEngine.popen_uci(str(cfg["bin"]), timeout=15)
            if "options" in cfg:
                valid_opts = {k: v for k, v in cfg["options"].items() if k in eng.options}
                if valid_opts:
                    eng.configure(valid_opts)
            _UCI_CACHE[cache_key] = eng
        eng = _UCI_CACHE[cache_key]
        limit = (
            chess.engine.Limit(time=cfg["move_time"])
            if "move_time" in cfg
            else chess.engine.Limit(depth=cfg.get("depth", 6))
        )
        return eng.play(board, limit, game=game).move

    if cfg["type"] == "stockfish":
        cache_key = f"sf::{cfg['bin']}"
        if cache_key not in _UCI_CACHE:
            eng = chess.engine.SimpleEngine.popen_uci(str(cfg["bin"]), timeout=15)
            _UCI_CACHE[cache_key] = eng
        eng = _UCI_CACHE[cache_key]
        configure_elo(eng, cfg["uci_elo"], threads=1)
        return eng.play(board, chess.engine.Limit(time=cfg.get("move_time", 0.1)), game=game).move

    raise ValueError(f"Tip de bot nesuportat: {cfg['type']}")


if __name__ == "__main__":
    print("Boți disponibili pe sistem:")
    for b in list_available_bots():
        print(f"  - [{b['elo']} Elo] {b['name']} ({b['id']}) -> {b['style']}")
