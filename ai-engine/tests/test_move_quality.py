import chess
import chess.engine
import pytest
import core.move_quality as q

@pytest.mark.parametrize('loss,brilliant,expected',[(0,False,'good'),(50,False,'good'),(51,False,'average'),(200,False,'blunder'),(10,True,'brilliant'),(40,True,'good')])
def test_categories(loss,brilliant,expected):
    assert q.classify(loss,brilliant)==expected


def test_opening_book_requires_known_position_and_move():
    assert q.review(chess.Board(),chess.Move.from_uci('e2e4'))['category']=='book'
    assert (' '.join(chess.Board().fen().split()[:4]),'g2g4') not in q.BOOK


def test_black_score_perspective_and_cache(monkeypatch):
    q.cached_review.cache_clear()
    b=chess.Board(); b.push_uci('a2a3')
    calls=[]
    class Engine:
        def configure(self, opts): pass
        def quit(self): calls.append('closed')
        def analyse(self, board, limit, **kwargs):
            info={'score':chess.engine.PovScore(chess.engine.Cp(0 if kwargs else 400),chess.WHITE),'pv':[chess.Move.from_uci('d7d5')]}
            return [info,info] if kwargs else info
    monkeypatch.setattr(q,'stockfish_path',lambda:'fake')
    monkeypatch.setattr(chess.engine.SimpleEngine,'popen_uci',lambda *a,**k:Engine())
    move=chess.Move.from_uci('e7e5')
    assert q.review(b,move)['category']=='blunder'
    assert q.review(b,move)['loss_cp']==400
    assert q.review(b,move)['white_cp']==400
    assert q.review(b,move)['best']['san']=='d5'
    assert calls==['closed']
    q.cached_review.cache_clear()


def test_async_review_returns_while_analysis_is_blocked(monkeypatch):
    import threading
    entered, release = threading.Event(), threading.Event()
    b = chess.Board(); b.push_uci('h2h3'); move = chess.Move.from_uci('h7h6')
    def slow(*args):
        entered.set()
        assert release.wait(5)
        return {'category':'average'}
    monkeypatch.setattr(q, 'cached_review', slow)
    key = (b.root().fen(), tuple(m.uci() for m in b.move_stack), move.uci())
    with q.STATE_LOCK: q.RESULTS.pop(key, None)
    try:
        assert q.review_async(b,move)['category']=='pending'
        assert entered.wait(1)
        assert q.review_async(b,move)['category']=='pending'
    finally:
        release.set()
        q.JOBS.join()
    assert q.review_async(b,move)['category']=='average'
