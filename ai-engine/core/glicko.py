"""Glicko-2, one period per result. https://www.glicko.net/glicko/glicko2.pdf"""
from math import exp, log, pi, sqrt

SCALE = 173.7178
INITIAL = (1500., 350., .06)


def update(player, results, tau=.5):
    rating, rd, sigma = player
    phi = rd / SCALE
    information = residual = 0.
    for opponent, deviation, score in results:
        g = 1 / sqrt(1 + 3 * (deviation / SCALE / pi) ** 2)
        expected = 1 / (1 + exp(g * (opponent - rating) / SCALE))
        information += g * g * expected * (1 - expected)
        residual += g * (score - expected)
    if not information:
        return rating, min(350., SCALE * sqrt(phi**2 + sigma**2)), sigma
    variance = 1 / information
    delta = residual * variance
    a = log(sigma**2)
    base = phi**2 + variance

    def f(x):
        t = exp(x)
        return t * (delta**2 - base - t) / (2 * (base + t)**2) - (x - a) / tau**2

    lo = a
    if delta**2 > base:
        hi = log(delta**2 - base)
    else:
        hi = a - tau
        while f(hi) < 0:
            hi -= tau
    left, right = f(lo), f(hi)
    while abs(hi - lo) > 1e-7:
        mid = lo + (lo - hi) * left / (right - left)
        value = f(mid)
        if value * right <= 0:
            lo, left = hi, right
        else:
            left /= 2
        hi, right = mid, value
    volatility = exp(lo / 2)
    squared = 1 / (1 / (phi**2 + volatility**2) + information)
    return rating + SCALE * squared * residual, min(350., SCALE * sqrt(squared)), volatility
