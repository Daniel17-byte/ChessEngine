from unittest.mock import Mock
import chess
import pytest
from search.mcts import MCTS
from search.repetition import prefer_progress, played_result, safe_replies
from api.study_routes import board_view

move = chess.Move.from_uci


def cycle(plies=7, missing='d1', pawn=False):
    board = chess.Board()
    if missing:
        board.remove_piece_at(chess.parse_square(missing))
    if pawn:
        board.set_piece_at(chess.G4, chess.Piece(chess.PAWN, chess.WHITE))
    for uci in ('g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1 f6g8').split()[:plies]:
        board.push_uci(uci)
    return board


@pytest.mark.parametrize('plies,missing,expected', [
    (3, 'd1', 'e7e5'), (7, 'd1', 'e7e5'), (7, 'd8', 'f6g8'),
    (3, None, 'f6g8'), (7, None, 'e7e5')])
def test_prefer_progress(plies, missing, expected):
    board = cycle(plies, missing)
    original = board.fen(), board.move_stack.copy()
    assert prefer_progress(board, move('f6g8'), lambda: [move('e7e5')]) == move(expected)
    assert (board.fen(), board.move_stack) == original


def test_keep_draw_if_only_alternative_hangs_knight_or_clock_expired():
    board = cycle(pawn=True)
    assert prefer_progress(board, move('f6g8'), lambda: [move('f6h5')]) == move('f6g8')
    assert prefer_progress(board, move('f6g8'), lambda: [move('e7e5')], 0) == move('f6g8')


def test_mate_in_one_is_unsafe():
    board = chess.Board()
    for uci in 'f2f3 e7e5 g2g4'.split():
        board.push_uci(uci)
    assert not safe_replies(board, chess.WHITE, 0, None)


def test_claim_by_intended_move_does_not_end_game():
    board = cycle()
    assert board.can_claim_threefold_repetition()
    assert played_result(board) == '*'
    assert not board_view(board)['finished']
    board.push_uci('f6g8')
    assert board_view(board)['result'] == '1/2-1/2'


def test_mcts_avoids_most_visited_draw_and_advances_correct_child():
    board = cycle()
    engine = MCTS(Mock(), 'cpu', {}, [], None)
    engine.draw_on_threefold = True
    engine._store(engine._position_key(board), ({move('f6g8'): .9, move('e7e5'): .1}, 0.))
    assert engine.search(board, simulations=1) == move('e7e5')
    assert engine._root.move == move('e7e5')


def test_guard_proven_mate_and_timeout():
    import time
    from search.repetition import guard_checking_line
    board = chess.Board()
    board.push_san('f3')
    board.push_san('e5')
    unsafe, safe = board.parse_san('g4'), board.parse_san('e4')
    history = board.move_stack.copy()
    assert guard_checking_line(board, unsafe, lambda: [safe], 0) == unsafe
    assert guard_checking_line(board, unsafe, lambda: [safe], time.monotonic()+1) == safe
    assert board.move_stack == history


def test_mating_net_prioritizes_interception_before_unrelated_moves():
    import time
    from unittest.mock import patch
    from search.repetition import guard_checking_line
    board = chess.Board('r1r5/3R3p/5pk1/p1b2p2/2Q5/6P1/PP2PP1P/5R1K b - - 4 22')
    chosen, irrelevant, defense = [board.parse_uci(s) for s in ('c5f2', 'c5b4', 'c8f8')]
    with patch('search.mate_search.forcing_mate', side_effect=[(move('c4f7'), 4), None]):
        result = guard_checking_line(board, chosen, lambda: [irrelevant, defense], time.monotonic()+1)
    assert result == defense and not board.move_stack
