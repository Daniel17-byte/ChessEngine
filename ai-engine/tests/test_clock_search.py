from unittest.mock import Mock, patch
import chess
import pytest
import torch
from core.chess_ai import ChessAI
from integrations.lichess.lichess_bot import search_plan, Runner


@pytest.mark.parametrize('color', [True, False])
def test_clock_lead(color):
    mine, rival = ('wtime', 'btime') if color else ('btime', 'wtime')
    state = {mine:180000, rival:180000, 'winc':2000, 'binc':2000}
    base, depth, sims = search_plan(state, color, 3, 4000)
    assert (depth, sims) == (3, 4000)
    state[rival] = 90000
    assert search_plan(state, color, 3, 4000)[1:] == (6, 7200)
    state[rival] = 10000
    budget, depth, sims = search_plan(state, color, 3, 4000)
    assert budget == pytest.approx(base + 6)
    assert (depth, sims) == (7, 8000)
    state['winc'] = state['binc'] = 60000
    assert search_plan(state, color, 3, 4000)[1:] == (3, 4000)
    state[mine] = 1000
    assert search_plan(state, color, 3, 4000) == (.1, 3, 4000)


def test_runner_applies_clock_plan():
    api, bot = Mock(), Mock()
    api.stream.return_value = iter([
        dict(type='gameFull', white={'id':'me'}, state=dict(status='started', moves='',
             wtime=180000, btime=10000, winc=2000, binc=2000)),
        dict(type='gameState',status='mate')])
    bot.mcts.last_mate = None
    bot.mcts.search.return_value = chess.Move.from_uci('e2e4')
    Runner(api, bot, 'me').game('id')
    kwargs = bot.mcts.search.call_args.kwargs
    assert kwargs['simulations'] == 8000 and kwargs['mate_depth'] == 7


def test_timeout_in_deeper_iteration_restores_stack_and_best_move():
    board = chess.Board()
    bot = ChessAI.__new__(ChessAI)
    bot._predict_policy = Mock(return_value=torch.zeros(1))
    def moves(b, *_):
        legal = list(b.legal_moves)
        return legal, legal[:2]
    bot._get_legal_and_top_model_moves = moves
    second = list(board.legal_moves)[1]
    bot._predict_policy_and_value = lambda b, _: (None, float(b.move_stack[0] == second))
    with patch('core.chess_ai.forced_mate', return_value=None), patch('core.chess_ai.time.monotonic',
            side_effect=lambda: 2 if len(board.move_stack) >= 3 else 0):
        move = bot.get_best_move_from_model(board, top_n=2, depth=7, deadline=1)
    assert move == second and bot.last_depth == 2
    assert board.fen() == chess.STARTING_FEN and not board.move_stack


def test_adaptive_root_can_find_fifth_move_without_widening_entire_tree():
    from core.chess_ai import adaptive_widths
    assert [adaptive_widths(t) for t in (.5, 1, 4, 9)] == [(3,3),(4,3),(5,4),(7,4)]
    board = chess.Board()
    bot = ChessAI.__new__(ChessAI)
    bot._predict_policy = Mock(return_value=torch.zeros(1))
    seen = set()
    def moves(b, pred, width, cache):
        seen.add((len(b.move_stack), width))
        legal = list(b.legal_moves)
        return legal, legal[:width]
    bot._get_legal_and_top_model_moves = moves
    fifth = list(board.legal_moves)[4]
    def evaluation(b, cache):
        score = float(b.move_stack[0] == fifth)
        return None, score if b.turn else -score
    bot._predict_policy_and_value = evaluation
    with patch('core.chess_ai.time.monotonic', return_value=0):
        move = bot.get_best_move_from_model(board, top_n=3, depth=3, deadline=5)
    assert move == fifth and bot.last_widths == (5,4)
    assert (1,4) in seen and (2,3) in seen
    assert not board.move_stack


def test_conversion_preference_is_bounded():
    from core.chess_ai import conversion_value
    assert conversion_value(.85, 5, 5) > conversion_value(.86, 5, 2)
    assert conversion_value(.99, 5, -4) > conversion_value(.85, 5, 5)
    assert conversion_value(.5, -2, -4) == .5
    assert conversion_value(-.4, 5, 3) == -.4


def test_blitz_trace_retains_depth_until_clocks_converge():
    extra = 0
    for own, rival, expected in [
        (187070,144090,7), (187770,139070,7), (193700,123470,8),
        (194280,119490,8), (190980,118660,8), (185400,117320,8),
        (186080,115260,8), (178960,113670,8), (150000,120000,7),
        (135000,120000,7), (128000,120000,5), (120000,120000,5)]:
        state = dict(wtime=own, btime=rival, winc=2000, binc=2000)
        budget, depth, _ = search_plan(state, True, 5, 4000, previous_extra=extra)
        assert depth == expected
        assert budget <= (own - 500) / 5000
        extra = depth - 5


def test_spare_time_extends_only_when_enabled():
    board = chess.Board()
    bot = ChessAI.__new__(ChessAI)
    bot._predict_policy = Mock(return_value=torch.zeros(1))
    bot._predict_policy_and_value = lambda *_: (None, .0)
    def moves(b, *_):
        legal = list(b.legal_moves)
        return legal, legal[:2]
    bot._get_legal_and_top_model_moves = moves
    with patch('core.chess_ai.time.monotonic', return_value=0):
        for enabled, target in [(True,5),(False,3)]:
            move = bot.get_best_move_from_model(board, top_n=3, depth=3,
                                                 deadline=10, extend_search=enabled)
            assert move in board.legal_moves
            assert bot.last_depth == bot.last_target == target
            assert not board.move_stack


def test_clock_limits_equal_clocks_and_reserve():
    from integrations.lichess.lichess_bot import clock_limits
    state = dict(wtime=180000, btime=180000, winc=2000, binc=2000)
    normal, maximum, depth, _ = clock_limits(state, False, 5, 4000, 'model')
    assert (normal, maximum) == (4, 5) and depth == 5
    assert clock_limits(state, True, 5, 4000, 'mcts')[0] is None
    state['btime'] = 1000
    assert clock_limits(state, False, 5, 4000, 'model')[:2] == (None, .1)
    assert clock_limits(state, True, 1, 4000, 'model')[2] == 1


@pytest.mark.parametrize('gap,swing,extended', [(.01, 0, True), (.4, .3, True), (.4, 0, False)])
def test_clock_extends_for_close_scores_or_swings(gap, swing, extended):
    board = chess.Board()
    bot = ChessAI.__new__(ChessAI)
    bot._predict_policy = Mock(return_value=None)
    moves = list(board.legal_moves)
    bot._get_legal_and_top_model_moves = lambda *_: (moves, moves[:2])
    def iteration(search, depth, previous):
        value = swing if depth >= 3 else 0
        search.root_scores = {moves[0]: value, moves[1]: value-gap}
        if depth == 4:
            assert search.deadline == pytest.approx((5 if extended else 3)-.055)
            raise TimeoutError
        return value, moves[0]
    with patch('core.chess_ai.time.monotonic', return_value=0), patch('core.chess_ai.Search.iteration', iteration):
        assert bot.get_best_move_from_model(board, top_n=2, depth=3,
            deadline=5, soft_deadline=3) == moves[0]
    assert bot.last_depth == 3 and not board.move_stack


def test_replay_uses_pre_move_clocks(tmp_path):
    from evaluation.benchmarks.replay_mistakes import clock_states
    pgn = tmp_path / 'clock.pgn'
    pgn.write_text('''[GameId "sample"]
[TimeControl "180+2"]

1. e4 { [%clk 0:03:00] } e5 { [%clk 0:02:58] } 2. Nf3 { [%clk 0:02:51] } *
''')
    board = chess.Board()
    board.push_san('e4')
    board.push_san('e5')
    state, plan = clock_states(pgn, [('sample', board, board.parse_san('Nf3'), None)], 5)['sample', 3]
    assert state == dict(wtime=180000, btime=178000, winc=2000, binc=2000)
    assert plan[0] < plan[1]


@pytest.mark.parametrize('strategy', ['model', 'hybrid', 'mcts'])
def test_december_blitz_limits(strategy):
    from integrations.lichess.lichess_bot import clock_limits
    for own, rival, ceiling in [(186,181,5.5), (173,193,5), (73,53,7),
                                (190,10,15), (30,10,1.3), (3,1,.3)]:
        state = dict(wtime=own*1000, btime=rival*1000, winc=2000, binc=2000)
        normal, maximum, depth, _ = clock_limits(state, True, 5, 4000, strategy)
        assert 0 < (normal or maximum) <= maximum
        assert maximum == pytest.approx(ceiling)
        if strategy != 'mcts':
            assert depth <= 11


@pytest.mark.parametrize('lead,seconds,target', [(0,5,5), (20,7,6), (40,9,8),
                                                  (60,12,10), (90,15,11), (106,15,11)])
def test_black_blitz_lead(lead, seconds, target):
    from integrations.lichess.lichess_bot import clock_limits
    state = dict(btime=162000, wtime=(162-lead)*1000, winc=2000, binc=2000)
    normal, maximum, depth, _ = clock_limits(state, False, 5, 4000, 'model')
    assert (maximum, depth) == (seconds, target)
    assert normal == pytest.approx(.8 * seconds)


def test_tactical_choice_gets_one_extra_iteration():
    board = chess.Board()
    board.push_san("e4")
    board.push_san("d5")
    capture = board.parse_san("exd5")
    bot = ChessAI.__new__(ChessAI)
    bot._predict_policy = Mock(return_value=None)
    bot._get_legal_and_top_model_moves = lambda *_: (list(board.legal_moves), [capture, board.parse_san("e5")])
    def iteration(search, depth, previous):
        search.root_scores = {capture: .3}
        if depth == 5:
            assert search.deadline == pytest.approx(5 - .055)
        return .3, capture
    with patch('core.chess_ai.time.monotonic', return_value=0), patch('core.chess_ai.Search.iteration', iteration):
        assert bot.get_best_move_from_model(board, top_n=2, depth=4,
            deadline=5, soft_deadline=3) == capture
    assert bot.last_depth == 5


@pytest.mark.parametrize('phase,fen', [
    (1, '5rk1/2p3pp/1b2pq2/3pP3/3P1P2/4B3/1P3P1P/3Q1R1K b - - 0 24'),
    (2, 'r5k1/2p3p1/1b2p2p/3pPq2/3P1P2/1Q2B1RP/1P3P1K/8 b - - 5 30'),
    (3, '4r3/2p2kp1/1bQ1p2p/3pPq2/1P1P1P2/4B1RP/5P1K/8 b - - 4 34'),
])
def test_odonata_middlegame_push(phase, fen):
    from integrations.lichess.lichess_bot import middlegame_push
    board = chess.Board(fen)
    state = dict(wtime=110000, btime=149000, binc=2000)
    assert middlegame_push(board, state, set(), 9) == (phase, 24)
    assert middlegame_push(board, state, {phase}, 9) is None
    for changes in (dict(btime=89000), dict(wtime=160000), dict(binc=0)):
        assert middlegame_push(board, state | changes, set(), 9) is None
    assert middlegame_push(board, state | dict(wtime=10000, btime=90000), set(), 9) == (phase, 15)
    board.fullmove_number = 41
    assert middlegame_push(board, state, set(), 9) is None


def test_five_full_searches_from_actual_book_exit():
    api, bot = Mock(), Mock()
    bot.opening_config = ('auto', 20)
    bot.mcts.last_simulations = 12000
    bot.mcts.last_mate = None
    line = 'e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O Be7 Re1 b5 Bb3 d6 h3'.split()
    b = chess.Board()
    events, flags = [], []
    for san in line:
        if b.turn:
            state = dict(type='gameState', status='started', moves=' '.join(m.uci() for m in b.move_stack),
                         wtime=180000, btime=180000, winc=2000, binc=2000)
            events.append(state if events else dict(type='gameFull', white={'id':'me'}, state=state))
        b.push_san(san)
    events.append(dict(type='gameState', status='mate'))
    api.stream.return_value = iter(events)

    def select(bot, board, strategy, simulations, **kwargs):
        move = board.parse_san(line[board.ply()])
        bot.last_book_move = move if board.ply() in (0, 2, 8) and bot.opening_config[0] == 'auto' else None
        if not bot.last_book_move:
            flags.append((bot.mcts.full_search, kwargs['deadline']))
        return move

    with patch('integrations.lichess.lichess_bot.choose_move', select), patch(
            'integrations.lichess.lichess_bot.time.monotonic', return_value=100):
        Runner(api, bot, 'me', clock='3+2', strategy='mcts', simulations=12000).game('id')
    assert flags == [(True, 118)] * 5 + [(False, 105)]
    assert not bot.mcts.full_search


def test_opening_budget_reserve():
    from integrations.lichess.lichess_bot import opening_budget
    state = dict(btime=180000, wtime=180000, binc=2000)
    assert opening_budget(state, False, 5) == 18
    assert opening_budget(state | dict(btime=140000), False, 5) == 12
    assert opening_budget(state | dict(btime=90000), False, 5) is None
    assert opening_budget(state | dict(binc=0), False, 5) is None


@pytest.mark.parametrize('color', [True, False])
def test_conversion_clock_bonus_is_conditional_and_bounded(color):
    from integrations.lichess.lichess_bot import clock_limits
    board = chess.Board('8/8/5k1p/6pP/1R4P1/1p2KP2/8/1r6 b - - 0 43')
    if color:
        board = board.mirror()
    def limits(own, opponent, board=board):
        white, black = (own, opponent) if color else (opponent, own)
        state = dict(wtime=white*1000, btime=black*1000, winc=2000, binc=2000)
        return clock_limits(state, color, 6, 12000, 'mcts', board=board)
    assert limits(120, 90) == (None, 10., 9, 22000)
    assert limits(120, 90, chess.Board())[1] == 8.
    assert limits(120, 120) == (None, 5., 6, 12000)
    assert limits(45, 15) == limits(45, 15, None)
    assert limits(120, 10)[1] <= 15.
    assert limits(2, 1) == limits(2, 1, None) == (None, .3, 6, 12000)


@pytest.mark.parametrize('count,target', [(5,17),(6,15),(7,15),(8,11),(10,11),
                                           (11,9),(14,9),(15,7),(20,7),(21,6)])
def test_endgame_mate_targets(count, target):
    from search.mate_search import mate_plan
    board = chess.Board()
    for sq in chess.scan_forward(board.occupied & ~board.kings):
        if board.occupied.bit_count() == count:
            break
        board.remove_piece_at(sq)
    assert mate_plan(board, 6, 5)[0] == target
    assert mate_plan(board, 6, .2) == (6, .25)
    assert mate_plan(board, 1, 10) == (1, .25)


def test_timed_mate_proof_records_completed_iterations():
    from search.mate_search import forced_mate, mate_plan
    board = chess.Board('7k/8/8/4K3/8/8/Q7/8 w - - 0 1')
    stats = {}
    assert mate_plan(board, 6, 5) == (17, .50)
    assert forced_mate(board, 9, stats=stats)[1] == 3
    assert stats['completed'] == 5
    assert forced_mate(board, 9, deadline=0, stats=stats) is None
    assert stats['completed'] == 1
    assert not board.move_stack
