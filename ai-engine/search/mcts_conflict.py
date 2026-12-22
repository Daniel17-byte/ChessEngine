"""Adapter for the native forcing-line comparison after competitive search."""
import time

from search import tactical_kernels as kernels


def resolve_conflict(engine, board, root, leader, policy, reviewed, finish, tactical, final, deadline):
    stats = engine.last_review
    stages = (('votes', leader), ('review', reviewed), ('conversion', finish),
              ('tactical', tactical), ('checking_line', final))
    changes = [(name, before.uci(), move.uci())
               for (_, before), (name, move) in zip(stages, stages[1:]) if move != before]
    if changes:
        stats['overrides'] = changes
    if leader == policy == final:
        return final
    stats.update(leader=leader.uci(), policy_top=policy.uci())
    if (engine.last_simulations < 32 or not kernels.standard(board)
            or not hasattr(kernels.backend, 'conflict_vote') or board.halfmove_clock >= 100):
        return final
    # Keep conversions, queen safety, checking-line proofs and repetition guards.
    if finish != reviewed or tactical != finish or tactical != final:
        stats['conflict'] = 'protected'
        return final
    if deadline is None and not changes and engine.last_simulations < 128:
        return final
    now = time.monotonic()
    stop = now + .035 if deadline is None else min(deadline - .004, now + .12)
    if stop - now < .003:
        stats['conflict'] = 'clock'
        return final
    moves = list(dict.fromkeys((final, leader, policy)))
    raw = [(m.from_square, m.to_square, m.promotion) for m in moves]
    guard = kernels.move_guard(board)
    if guard is None or any(guard.outcome(m) != 'play' or guard.repetition(m) != 1 for m in raw):
        stats['conflict'] = 'terminal_or_repeat'
        return final
    visits = {c.move: c.visit_count for c in root.children}
    counts = [visits.get(m, 0) for m in moves]
    cancel = getattr(engine, 'cancel_event', None)
    history = kernels.reversible_keys(board)
    result = kernels.backend.conflict_scores(history, board.halfmove_clock, raw,
                                             stop - time.monotonic(), cancel)
    if cancel is not None and cancel.is_set():
        raise TimeoutError
    if result is None:
        stats['conflict'] = 'incomplete'
        return final
    depth, scores, nodes = result
    idx, reason = kernels.backend.conflict_vote(
        scores, depth, counts, moves.index(leader), moves.index(policy),
        board.gives_check(policy) or board.is_capture(policy),
        final == reviewed and stats.get('reason') == 'search')
    stats.update(conflict=reason, forcing_depth=depth, forcing_nodes=nodes,
                 forcing_cp={m.uci(): v for m, v in zip(moves, scores)},
                 forcing_ms=round((time.monotonic() - now) * 1000, 2))
    if idx:
        # A newly proposed alternative must pass the same safety guard.
        from search.repetition import tactical_choice
        if time.monotonic() >= stop:
            stats['conflict'] = 'clock'
            return final
        checked = tactical_choice(board, moves[idx], lambda: [final], stop)
        if checked != moves[idx] or time.monotonic() >= stop:
            stats['conflict'] = 'veto' if checked != moves[idx] else 'clock'
            return final
        child = board.copy()
        child.push(moves[idx])
        # Do not let a material comparison introduce an immediate drawing claim.
        if child.can_claim_fifty_moves() or child.can_claim_threefold_repetition():
            stats['conflict'] = 'claimable_draw'
            return final
        stats.setdefault('overrides', []).append(('conflict', final.uci(), moves[idx].uci()))
    return moves[idx]
