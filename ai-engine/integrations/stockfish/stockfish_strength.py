"""Use the installed engine's UCI Elo scale, never a guessed Skill mapping."""
from functools import lru_cache
import chess.engine
from integrations.stockfish.stockfish_path import stockfish_path


def elo_bounds(engine):
    option = engine.options.get('UCI_Elo')
    if option is None or 'UCI_LimitStrength' not in engine.options:
        raise ValueError('This Stockfish build does not support UCI Elo')
    return option.min, option.max


def configure_elo(engine, rating, threads=1):
    low, high = elo_bounds(engine)
    if type(rating) is not int or not low <= rating <= high:
        raise ValueError(f'Stockfish UCI Elo must be between {low} and {high}')
    engine.configure({'UCI_LimitStrength': True, 'UCI_Elo': rating, 'Threads': threads})
    return f'Stockfish {rating} (UCI Elo)'


@lru_cache(maxsize=1)
def installed_elo_options():
    with chess.engine.SimpleEngine.popen_uci(stockfish_path(), timeout=5) as engine:
        low, high = elo_bounds(engine)
        ratings = sorted({low, high, *range(((low+99)//100)*100, high+1, 100)})
        return {'min': low, 'max': high, 'ratings': ratings,
                'default': min(high, max(low, 2000)), 'engine': engine.id.get('name', 'Stockfish')}
