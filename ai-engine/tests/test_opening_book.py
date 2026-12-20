from unittest.mock import Mock, patch
import chess
import pytest
from core.chess_ai import ChessAI
from integrations.lichess.lichess_bot import choose_move
from search.opening_book import book_move, settings, MOVES, reader
from api.study_routes import participant_config


@pytest.mark.parametrize('name', MOVES)
def test_preferred_line_and_limit(name):
    b = chess.Board()
    for move in MOVES[name]:
        assert book_move(b, (name, 8)) == move
        b.push(move)
    assert book_move(b, (name, 1)) is None
    assert book_move(b, ('off', 8)) is None


@pytest.mark.parametrize('strategy', ['model', 'mcts'])
def test_local_and_lichess_sicilian_and_exit(strategy):
    b = chess.Board()
    b.push_san('e4')
    bot = ChessAI.__new__(ChessAI)
    bot.opening_config = ('sicilian', 1)
    bot.mcts = Mock()
    bot.last_mate = bot.mcts.last_mate = None
    bot.get_best_move_from_model = Mock()
    assert bot.select_move(b, strategy) == choose_move(bot, b, strategy) == b.parse_san('c5')
    bot.mcts.search.assert_not_called()
    bot.get_best_move_from_model.assert_not_called()
    b.push_san('c5')
    bot.get_best_move_from_model.return_value = bot.mcts.search.return_value = b.parse_san('Nc3')
    assert choose_move(bot, b, strategy) == b.parse_san('Nc3')
    assert bot.select_move(b, strategy) == b.parse_san('Nc3')


def test_miss_custom_fen_and_weighted_selection():
    b = chess.Board()
    with patch('search.opening_book.reader') as source:
        source.return_value.find_all.return_value = []
        b.push_san('d4')
        assert book_move(b, ('sicilian', 8)) is None
    assert book_move(chess.Board(b.fen()), ('auto', 8)) is None
    if reader():
        with patch('search.opening_book.random.choices', side_effect=lambda moves, **kw: [moves[0]]) as choose:
            assert book_move(b, ('auto', 8)) in b.legal_moves
            assert len(choose.call_args.kwargs['weights']) > 1


@pytest.mark.parametrize('data', [{'opening':'bogus'}, {'bookMoves':0}, {'bookMoves':True}, {'bookMoves':21}])
def test_invalid_settings(data):
    with pytest.raises(ValueError):
        settings(data)


def test_api_before_first_move_and_change():
    import api.app as app
    client = app.app.test_client()
    data = dict(matchId='book-test', playerColor='black', opening='queens-gambit', bookMoves=2)
    try:
        assert client.post('/api/game/start_new_game', json=data).json['ai_move'] == 'd2d4'
        assert client.get('/api/game/models?matchId=book-test').json['opening'] == 'queens-gambit'
        result = client.post('/api/game/models', json=dict(matchId='book-test', opening='off')).json
        assert result['opening'] == 'off' and result['bookMoves'] == 2
        assert participant_config(data)['opening'] == 'queens-gambit'
    finally:
        app.game_sessions.pop('book-test', None)


@pytest.mark.parametrize('strategy', ['model', 'mcts', 'hybrid'])
def test_default_first_moves_local_and_lichess(strategy):
    board = chess.Board()
    bot = ChessAI.__new__(ChessAI)
    bot.opening_config = settings({})
    bot.mcts = Mock()
    with patch('search.opening_book.reader', return_value=None):
        for san in ('e4', 'c5'):
            expected = board.parse_san(san)
            assert bot.select_move(board, strategy) == expected
            assert choose_move(bot, board, strategy) == expected
            board.push(expected)
    bot.mcts.search.assert_not_called()


def test_auto_returns_to_book_after_first_move_or_other_white_opening():
    for line, reply in [('e4 c5', 'Nc3'), ('d4', 'Nf6')]:
        board = chess.Board()
        for san in line.split():
            board.push_san(san)
        expected = board.parse_san(reply)
        with patch('search.opening_book.reader') as source:
            source.return_value.find_all.return_value = [Mock(move=expected, weight=1)]
            assert book_move(board, settings({})) == expected
