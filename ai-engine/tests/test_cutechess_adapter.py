import chess
from integrations.uci.miguel_uci import parse_position
from evaluation.elo.cutechess_elo import summarize


def test_uci_position_reconstructs_moves_and_fen():
    board=parse_position('position startpos moves e2e4 e7e5')
    assert board.fullmove_number==2
    assert board.turn==chess.WHITE
    assert parse_position('position fen '+board.fen()).fen()==board.fen()


def test_summary_excludes_capped_draws(tmp_path):
    path=tmp_path/'games.pgn'
    path.write_text('[White "Miguel-policy"]\n[Black "Stockfish-2000"]\n[Result "1/2-1/2"]\n\n1. e4 e5 1/2-1/2\n\n[White "Miguel-policy"]\n[Black "Stockfish-2000"]\n[Result "0-1"]\n\n1. f3 e5 2. g4 Qh4# 0-1\n')
    assert summarize(path)==dict(wins=0,draws=0,losses=1,excluded=1)
