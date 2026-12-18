from unittest.mock import Mock
import chess
import chess.engine
import json

from evaluation.benchmarks import postgame, admin_suite
from search.opening_book import validate_book


def test_replay_review_only_records_confirmed_mistakes(tmp_path, monkeypatch):
    monkeypatch.setattr(postgame, 'ROOT', tmp_path)
    game = dict(id='sample01', fen=chess.STARTING_FEN, moves='e2e4 e7e5', white=False)
    def line(move, cp):
        return dict(pv=[chess.Move.from_uci(move)],
                    score=chess.engine.PovScore(chess.engine.Cp(cp), chess.BLACK))
    top, bad = line('c7c5', 50), line('e7e5', -190)
    engine = Mock()
    engine.analyse.side_effect = [top, bad, [top, bad]]
    report = postgame.review(engine, game)
    assert report['decisions'] == 1
    assert report['mistakes'][0]['category'] == 'blunder'
    (tmp_path/'sample01.json').write_text(json.dumps(report))
    rows = postgame.snapshot()
    [(category, board, target, original, clocks)] = admin_suite.positions('recent', rows)
    assert board.peek().uci() == 'e2e4' and board.turn == chess.BLACK
    assert target == 'c7c5' and original == 'e7e5'
    engine.analyse.side_effect = [top, bad, [bad, top]]
    assert not postgame.review(engine, game)['mistakes']


def test_book_second_opinion(monkeypatch):
    board = chess.Board()
    for san in 'e4 e5 f4 exf4 Nf3 g5 Bc4'.split():
        board.push_san(san)
    played, better = board.parse_san('Bg7'), board.parse_san('g4')
    book = Mock()
    book.find_all.return_value = [Mock(move=played), Mock(move=better)]
    monkeypatch.setattr('search.opening_book.reader', lambda: book)
    bot = Mock(last_depth=3)
    bot._top_legal_model_moves.return_value = ([], [better])
    bot.get_best_move_from_model.return_value = better
    assert validate_book(bot, board, ('auto', 8), played) == better
    assert validate_book(bot, board, ('auto', 8), played, deadline=0) == played
    assert validate_book(bot, board, ('sicilian', 8), played) == played
    assert board.ply() == 7


def test_quiet_knight_fork_outside_policy():
    from search.repetition import tactical_choice
    board = chess.Board('7k/8/8/8/5n2/8/P7/2Q3K1 w - - 0 1')
    bad = board.parse_san('a3')
    safe = board.parse_san('Qd1')
    assert tactical_choice(board, bad, lambda: [safe]) == safe
