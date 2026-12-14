from unittest.mock import Mock
import chess
from lichess_bot import policy_move, board_from_state, challenge_allowed


def test_policy_never_uses_search():
    bot=Mock()
    board=chess.Board()
    bot.get_best_move_from_model.return_value=chess.Move.from_uci('e2e4')
    assert policy_move(bot,board).uci()=='e2e4'
    bot.get_best_move_from_model.assert_called_once_with(board,top_n=1,depth=1)
    bot.mcts.search.assert_not_called()


def test_reconstruct_server_position():
    board=board_from_state('startpos',{'moves':'e2e4 e7e5 g1f3'})
    assert board.turn==chess.BLACK
    assert board.piece_at(chess.F3).piece_type==chess.KNIGHT


def test_only_standard_live_casual_by_default():
    challenge={'variant':{'key':'standard'},'speed':'blitz','rated':False}
    assert challenge_allowed(challenge)
    assert not challenge_allowed({**challenge,'rated':True})
    assert challenge_allowed({**challenge,'rated':True},allow_rated=True)
    assert not challenge_allowed({**challenge,'variant':{'key':'chess960'}})
    assert not challenge_allowed({**challenge,'speed':'ultraBullet'})


def auto_runner():
    from lichess_bot import Runner
    api=Mock()
    api.request.side_effect=lambda path,**kw: (
        {'nowPlaying':[]} if path=='/api/account/playing' else
        {'out':[]} if path=='/api/challenge' else
        {'perfs':{'blitz':{'rating':1600}}} if path=='/api/account' else
        {'challenge':{'id':'outgoing1'}})
    api.stream.return_value=iter([{'id':'otherbot','perfs':{'blitz':{'rating':1700}}}])
    runner=Runner(api,Mock(),'miguelv2_bot',auto_challenge=True)
    runner.connected=True
    return runner


def test_automatically_sends_rated_challenge_and_does_not_duplicate():
    runner=auto_runner()
    runner.auto_step()
    runner.api.request.assert_any_call('/api/challenge/otherbot',post=True,
        data={'rated':'true','clock.limit':180,'clock.increment':2,'color':'random','variant':'standard'})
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
    runner.api.request.side_effect=lambda path,**kw: {'out':[{'id':'old'}]} if path=='/api/challenge' else {}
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
