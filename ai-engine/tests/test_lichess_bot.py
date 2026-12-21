from unittest.mock import Mock
import chess
from integrations.lichess.lichess_bot import policy_move, board_from_state, challenge_allowed


def test_model_dispatch_uses_three_candidates_without_mcts():
    bot=Mock()
    board=chess.Board()
    bot.get_best_move_from_model.return_value=chess.Move.from_uci('e2e4')
    assert policy_move(bot,board).uci()=='e2e4'
    bot.get_best_move_from_model.assert_called_once_with(board,top_n=3,depth=3,deadline=None)
    bot.mcts.search.assert_not_called()


def test_reconstruct_server_position():
    board=board_from_state('startpos',{'moves':'e2e4 e7e5 g1f3'})
    assert board.turn==chess.BLACK
    assert board.piece_at(chess.F3).piece_type==chess.KNIGHT


def test_standard_casual_any_rating_and_speed_by_default():
    challenge={'challenger':{'rating':2000},'variant':{'key':'standard'},'speed':'blitz','rated':False}
    assert challenge_allowed(challenge)
    for rating in (1999, None, "2000"):
        assert challenge_allowed({**challenge, "challenger": {"rating": rating}})
    assert not challenge_allowed({**challenge,'rated':True})
    assert challenge_allowed({**challenge,'rated':True},allow_rated=True)
    assert not challenge_allowed({**challenge,'variant':{'key':'chess960'}})
    assert challenge_allowed({**challenge,'speed':'ultraBullet'})


def auto_runner():
    from integrations.lichess.lichess_bot import Runner
    api=Mock()
    api.request.side_effect=lambda path,**kw: (
        {'nowPlaying':[]} if path=='/api/account/playing' else
        {'out':[]} if path=='/api/challenge' else
        {'perfs':{'blitz':{'rating':1600}}} if path=='/api/account' else
        {'challenge':{'id':'outgoing1'}})
    api.stream.return_value=iter([{'id':'otherbot','perfs':{'blitz':{'rating':2100},'bullet':{'rating':2001}}}])
    runner=Runner(api,Mock(),'miguelv2_bot',auto_challenge=True)
    runner.connected=True
    return runner


def test_automatically_sends_rated_challenge_and_does_not_duplicate():
    runner=auto_runner()
    runner.auto_step()
    runner.api.request.assert_any_call('/api/challenge/otherbot',post=True,
        data={'rated':'true','clock.limit':180,'clock.increment':2,'color':'random','variant':'standard'})
    runner.api.stream.assert_called_once_with('/api/bot/online?nb=512')
    assert runner.pending=='outgoing1'
    count=runner.api.request.call_count
    runner.auto_step()
    assert runner.api.request.call_count==count
    assert runner.allow_rated


def test_does_not_challenge_while_playing_or_disconnected():
    runner=auto_runner()
    runner.active.add('existing')
    runner.auto_step()
    runner.api.request.assert_not_called()
    runner.active.clear(); runner.connected=False
    runner.auto_step()
    runner.api.request.assert_not_called()


def test_cancels_expired_outgoing_before_next_challenge():
    runner=auto_runner()
    runner.pending='old';runner.pending_until=0
    runner.api.request.side_effect=lambda path,**kw: {'out':[{'id':'old'}]} if path=='/api/challenge' else {'nowPlaying': []}
    runner.auto_step()
    runner.api.request.assert_any_call('/api/challenge/old/cancel',post=True)
    runner.api.stream.assert_not_called()
    assert runner.pending is None


def test_restores_existing_server_game_instead_of_challenging():
    runner=auto_runner()
    runner.api.request.side_effect=None
    runner.api.request.return_value={'nowPlaying':[{'gameId':'existing'}]}
    runner.event=Mock()
    runner.auto_step()
    runner.event.assert_called_once_with({'type':'gameStart','game':{'id':'existing'}})
    runner.api.stream.assert_not_called()


def test_model_dispatch_for_black():
    from integrations.lichess.lichess_bot import choose_move
    bot = Mock(last_mate=None)
    board = board_from_state('startpos', {'moves': 'e2e4'})
    choose_move(bot, board, 'model')
    assert bot.is_white is False
    bot.get_best_move_from_model.assert_called_once_with(board, top_n=3, depth=3, deadline=None)
    bot.mcts.search.assert_not_called()


def test_server_turn_uses_black_clock_once():
    from integrations.lichess.lichess_bot import Runner
    from unittest.mock import patch
    api, bot = Mock(), Mock()
    state = dict(type='gameState', status='started', moves='e2e4',
                 wtime=180000, winc=2000, btime=1500, binc=2000)
    api.stream.return_value = iter([
        dict(type='gameFull', white={'id': 'other'}, state=state),
        state, dict(type='gameState', status='mate')
    ])
    bot.mcts.last_mate = None
    bot.mcts.search.return_value = chess.Move.from_uci('e7e5')
    runner = Runner(api, bot, 'miguel', strategy='mcts', simulations=200)
    with patch('integrations.lichess.lichess_bot.time.monotonic', return_value=100):
        runner.game('test')
    bot.mcts.search.assert_called_once_with(bot.board, simulations=200, add_noise=False, deadline=100.2, mate_depth=3)
    api.request.assert_called_once_with('/api/bot/game/test/move/e7e5', post=True)
    bot.get_best_move_from_model.assert_not_called()


def test_clock_budget():
    from integrations.lichess.lichess_bot import search_budget
    assert search_budget({}, chess.WHITE) is None
    assert search_budget({'wtime': 400, 'winc': 2000}, chess.WHITE) == 0
    assert search_budget({'wtime': 35500, 'winc': 2000}, chess.WHITE) == 2.5


def test_search_deadline_preserves_policy_and_completed_visits():
    from search.mcts import MCTS
    from unittest.mock import patch
    board = chess.Board()
    preferred = chess.Move.from_uci('e2e4')
    other = chess.Move.from_uci('a2a3')
    search = MCTS(Mock(), 'cpu', {}, [], None, batch_size=1)
    search._store(search._position_key(board), ({other: 0.01, preferred: 0.99}, 0.0))
    assert search.search(board, deadline=0) == preferred
    assert search.last_simulations == 0
    child = board.copy()
    child.push(preferred)
    search._store(search._position_key(child), ({}, -0.5))
    with patch('search.mcts.time.monotonic', side_effect=[1, 3]):
        assert search.search(board, simulations=200, deadline=2) == preferred
    assert search.last_simulations == 1
    assert not board.move_stack


def test_mate_in_two_beats_actual_third_repetition_for_both_strategies():
    from integrations.lichess.lichess_bot import choose_move
    board = board_from_state('7k/8/5K2/8/8/8/7Q/8 b - - 0 1', {
        'moves': 'h8g8 h2a2 g8h8 a2h2 h8g8 h2a2 g8h8'})
    assert not board.is_repetition(3)
    board.push_uci('a2h2')
    assert board.is_repetition(3)
    board.pop()
    history = board.move_stack.copy()
    for strategy in ('model', 'mcts'):
        from core.chess_ai import ChessAI
        from search.mcts import MCTS
        bot = ChessAI.__new__(ChessAI)
        bot.mcts = MCTS(Mock(), 'cpu', {}, [], None)
        move = choose_move(bot, board, strategy)
        assert board.move_stack == history
        assert move.uci() in ('f6f7', 'a2a7', 'a2g2')
        bot.mcts.model.assert_not_called()
        board.push(move)
        assert not board.is_game_over(claim_draw=True)
        for reply in list(board.legal_moves):
            board.push(reply)
            board.push(choose_move(bot, board, strategy))
            assert board.is_checkmate()
            board.pop()
            board.pop()
        board.pop()


def test_black_mate_and_expired_budget():
    from search.mate_search import forced_mate
    board = chess.Board('7k/8/5K2/8/8/8/Q7/8 w - - 0 1').mirror()
    assert forced_mate(board)[1] == 2
    assert forced_mate(board, deadline=0) is None
    board = board_from_state('startpos', {'moves': 'f2f3 e7e5 g2g4'})
    assert forced_mate(board, deadline=0) == (chess.Move.from_uci('d8h4'), 1)


def test_lichess_search_scores_third_occurrence_as_draw():
    from search.mcts import MCTS
    board = board_from_state('startpos', {'moves': 'g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1'})
    search = MCTS(Mock(), 'cpu', {}, [], None, batch_size=1)
    search.draw_on_threefold = True
    repeat = chess.Move.from_uci('f6g8')
    search._store(search._position_key(board), ({repeat: 1.0}, 0.0))
    assert search.search(board, simulations=1) == repeat
    assert search._root.visit_count == 1
    assert search._root.q_value == 0


def test_mate_in_three_needs_five_plies_and_survives_all_defenses():
    from core.chess_ai import ChessAI
    from search.mcts import MCTS
    from search.mate_search import forced_mate
    from integrations.lichess.lichess_bot import choose_move
    board = chess.Board('7k/8/8/4K3/8/8/Q7/8 w - - 0 1')
    assert forced_mate(board, depth=4) is None
    bot = ChessAI.__new__(ChessAI)
    bot.mcts = MCTS(Mock(), 'cpu', {}, [], None)
    for strategy in ('model', 'mcts'):
        move = choose_move(bot, board, strategy, depth=5)
        assert bot.select_move(board, strategy, depth=5) == move
        board.push(move)
        assert not board.is_game_over()
        for reply in list(board.legal_moves):
            board.push(reply)
            assert forced_mate(board, depth=3)
            board.pop()
        board.pop()
    assert not board.move_stack


def test_partial_mate_proof_never_overrides_model():
    from unittest.mock import patch
    from search.mate_search import forced_mate
    board = chess.Board('7k/8/5K2/8/8/8/Q7/8 w - - 0 1')
    before = board.fen()
    with patch('search.mate_search.time.monotonic', side_effect=[1, 3]):
        assert forced_mate(board, depth=5, deadline=2) is None
    assert board.fen() == before and not board.move_stack


def test_bullet_clock():
    runner = auto_runner()
    runner.clock = '1+0'
    runner.auto_step()
    runner.api.request.assert_any_call('/api/challenge/otherbot', post=True,
        data={'rated':'true','clock.limit':60,'clock.increment':0,'color':'random','variant':'standard'})


def test_darkwake_does_not_start_games(monkeypatch):
    from integrations.lichess import lichess_bot as bot
    monkeypatch.setattr(bot.sys, 'platform', 'darwin')
    monkeypatch.setattr(bot.subprocess, 'check_output', lambda *a, **k: '  "AppleClamshellState" = Yes')
    runner = auto_runner()
    runner.auto_step()
    runner.api.stream.assert_not_called()
    assert runner.pending is None
    runner.event(dict(type='challenge', challenge=dict(id='inc', challenger={'id':'other'},
                      variant={'key':'standard'}, speed='blitz', rated=True)))
    runner.api.request.assert_called_with('/api/challenge/inc/decline', post=True)
    monkeypatch.setattr(bot.subprocess, 'check_output', lambda *a, **k: '  "AppleClamshellState" = No')
    assert bot.ready_for_game()


def test_game_appears_while_selecting_opponent():
    runner = auto_runner()
    runner.event = Mock()
    playing = iter([[], [{'gameId':'already'}]])
    def request(path, **kw):
        assert not kw.get('post')
        if path == '/api/account/playing':
            return {'nowPlaying': next(playing)}
        return {'out': [], 'perfs': {}}
    runner.api.request.side_effect = request
    runner.auto_step()
    runner.event.assert_called_once_with({'type':'gameStart','game':{'id':'already'}})


def test_late_acceptance_pauses_next_challenge():
    runner = auto_runner()
    runner.pending = 'old'
    runner.pending_until = 0
    runner.auto_step()
    runner.api.stream.assert_not_called()
    assert not runner.pending


def test_reconnected_games_are_isolated_and_cancel_ponder():
    from unittest.mock import patch
    runner = auto_runner()
    runner.current_ponder = Mock()
    runner.api.request.return_value = {'nowPlaying':[{'gameId':'one'}, {'gameId':'two'}]}
    runner.api.request.side_effect = None
    with patch('integrations.lichess.lichess_bot.threading.Thread') as thread:
        runner.restore_games()
        runner.restore_games()
        assert thread.call_count == 2
        a, b = [call.kwargs['args'][1] for call in thread.call_args_list]
        assert a is not b and a.mcts is not b.mcts
        assert a.mcts._cache is not b.mcts._cache
        assert a._recent_predictions is not b._recent_predictions
        assert runner.current_ponder.cancel.set.called
        runner.auto_step()
        runner.api.stream.assert_not_called()


def test_pending_outgoing_blocks_incoming():
    runner = auto_runner()
    runner.api.request.side_effect = lambda path, **kw: {'nowPlaying': [], 'out':[{'id':'other'}]}
    runner.event(dict(type='challenge',challenge=dict(id='inc', challenger={'id':'rival'},
                 variant={'key':'standard'},speed='blitz',rated=True)))
    runner.api.request.assert_called_with('/api/challenge/inc/decline', post=True)


def test_outgoing_clock_does_not_limit_incoming_games(monkeypatch):
    monkeypatch.setattr('integrations.lichess.lichess_bot.ready_for_game', lambda: True)
    for speed, control in [
        ('bullet', dict(type='clock', limit=60, increment=0)),
        ('rapid', dict(type='clock', limit=600, increment=5)),
        ('classical', dict(type='clock', limit=3600, increment=30)),
        ('correspondence', dict(type='correspondence', daysPerTurn=3)),
        ('correspondence', dict(type='unlimited')),
    ]:
        runner = auto_runner()
        runner.clock = '3+2'
        runner.event(dict(type='challenge', challenge=dict(
            id='inc', challenger={'id': 'player', 'rating': 950},
            variant={'key': 'standard'}, speed=speed, rated=True, timeControl=control)))
        runner.api.request.assert_called_with('/api/challenge/inc/accept', post=True)
        assert runner.pending == 'inc'


def test_correspondence_move_without_increment():
    runner = auto_runner()
    runner.clock = '3+2'
    runner.bot.mcts.last_mate = None
    runner.bot.mcts.search.return_value = chess.Move.from_uci('e7e5')
    runner.api.stream.return_value = iter([
        dict(type='gameFull', white={'id': 'player'}, clock=None, daysPerTurn=3,
             perf={'key': 'correspondence'}, state=dict(status='started', moves='e2e4',
             wtime=259200000, btime=259200000, winc=None, binc=None)),
        dict(type='gameState', status='resign', moves='e2e4 e7e5'),
    ])
    runner.game('corr')
    runner.api.request.assert_called_once_with('/api/bot/game/corr/move/e7e5', post=True)
