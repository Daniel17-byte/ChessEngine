"""Repetition decisions for competitive play, always using the real move stack."""
import logging
import time
import chess
from search import tactical_kernels as kernels
from search.tactical_kernels import evaluation as native_eval, move_guard

LOG = logging.getLogger(__name__)


def _raw(move):
    return move.from_square, move.to_square, move.promotion


def played_result(board):
    # A claim based on an intended move must not stop play before it is chosen.
    result = board.result()
    if result == '*' and (board.is_repetition(3) or board.is_fifty_moves()):
        return '1/2-1/2'
    return result


def material(board, side):
    result = native_eval(board, 'material', side, False)
    if result is not None:
        return result
    return sum(value * (len(board.pieces(piece, side)) - len(board.pieces(piece, not side)))
               for piece, value in enumerate((1, 3, 3, 5, 9), start=1))


def prefer_progress(board, chosen, alternatives, deadline=None, *, guard=None):
    """Lazy alternatives are ordered by the engine, not by legal move order."""
    if len(board.move_stack) < 3 or board.halfmove_clock < 3 or board.is_irreversible(chosen):
        return chosen
    side = board.turn
    lead = material(board, side)
    if lead < 0:
        return chosen

    guard = guard or move_guard(board)
    occurrences = guard.repetition(_raw(chosen)) if guard else None
    work = None
    if occurrences is None:
        work = board.copy()
        work.push(chosen)
        occurrences = 3 if work.is_repetition(3) else 2 if work.is_repetition(2) else 1
        work.pop()
    if occurrences < 2 or (occurrences == 2 and lead == 0):
        return chosen

    for candidate in alternatives():
        if deadline is not None and time.monotonic() >= deadline:
            break
        if candidate == chosen:
            continue
        safe = guard.progress(_raw(candidate)) if guard else None
        if safe is None:
            if work is None:
                work = board.copy()
            work.push(candidate)
            safe = work.is_checkmate() or (
                not work.is_game_over() and not work.is_repetition(2)
                and not work.can_claim_threefold_repetition() and not work.can_claim_fifty_moves()
                and safe_replies(work, side, lead, deadline))
            work.pop()
        elif deadline is not None and time.monotonic() >= deadline:
            break
        if safe:
            LOG.info("Avoided repetition %s -> %s (material %+d)", chosen, candidate, lead)
            return candidate
    return chosen


def safe_replies(board, side, lead, deadline):
    # Conservative guard: don't trade a draw for mate or a lost material edge.
    try:
        safe = native_eval(board, 'safe_replies', side, lead, deadline=deadline)
    except TimeoutError:
        return False
    if safe is not None:
        return safe
    for reply in board.legal_moves:
        if deadline is not None and time.monotonic() >= deadline:
            return False
        tactical = board.is_capture(reply) or reply.promotion
        if not tactical and not board.gives_check(reply):
            continue
        board.push(reply)
        unsafe = board.is_checkmate() or (tactical and material(board, side) < lead)
        board.pop()
        if unsafe:
            return False
    return True


def protected_move(board, chosen, alternatives, deadline=None, *, rejected=()):
    """Preserve engine ranking unless the chosen move allows immediate mate or pat."""
    from search.mate_search import forced_mate

    if deadline is not None and time.monotonic() >= deadline:
        return chosen
    guard = move_guard(board)
    if guard is not None and hasattr(guard, 'protect') and board.halfmove_clock < 100:
        raw = guard.protect(_raw(chosen), board.is_irreversible(chosen),
                            lambda: ((_raw(m), m in rejected) for m in alternatives()),
                            None if deadline is None else deadline - time.monotonic())
        if raw is not None:
            return chess.Move(*raw)
    chosen = prefer_progress(board, chosen, lambda: (m for m in alternatives() if m not in rejected),
                             deadline, guard=guard)
    if deadline is not None and time.monotonic() >= deadline:
        return chosen

    def outcome(move):
        if guard:
            result = guard.outcome(_raw(move))
            if result is not None:
                return result
        work = board.copy()
        work.push(move)
        try:
            if work.is_checkmate():
                return 'win'
            if work.is_game_over() or work.is_repetition(3) or work.is_fifty_moves():
                return 'draw'
            if forced_mate(work, 1):
                return 'loss'
            return 'play'
        finally:
            work.pop()

    danger = outcome(chosen)
    if danger == 'draw':
        work = board.copy(stack=False)
        work.push(chosen)
        # Repetition was handled separately, including saving draws.
        if not work.is_stalemate() or material(work, board.turn) <= 0:
            return chosen
        work.pop()
    elif danger != 'loss':
        return chosen

    fallback = chosen
    for move in alternatives():
        if deadline is not None and time.monotonic() >= deadline:
            break
        if move == chosen:
            continue
        result = outcome(move)
        if result == 'win':
            return move
        if result == 'draw' and danger == 'loss' and fallback == chosen:
            fallback = move
        if result != 'play':
            continue
        if danger == 'draw':
            work.push(move)
            safe = safe_replies(work, board.turn, 1, deadline)
            work.pop()
            if not safe:
                continue
        LOG.info("Tactical defense %s -> %s (%s)", chosen, move, danger)
        return move
    return fallback


def prevent_stalemate(board, chosen):
    """Last line of defense, independent of policy, pondering and search timeout."""
    if chosen is None:
        return chosen
    work = board.copy(stack=False)
    work.push(chosen)
    if not work.is_stalemate() or material(board, board.turn) <= 0:
        return chosen
    from search.endgames import table_move
    from search.mate_search import forced_mate
    exact = table_move(board, time.monotonic() + .005)
    if exact is not None:
        return exact
    guard = move_guard(board)
    if guard:
        replacement = chess.Move(*guard.avoid_stalemate(_raw(chosen)))
        if replacement != chosen:
            LOG.warning("Stalemate avoided: %s -> %s", chosen, replacement)
        return replacement
    work = board.copy()
    # With no tables, require an alternative retaining an edge after every capture.
    for move in board.legal_moves:
        if move == chosen:
            continue
        work.push(move)
        try:
            if work.is_checkmate():
                return move
            if (work.is_game_over() or work.is_repetition(3) or work.is_fifty_moves()
                    or forced_mate(work, 1) or not safe_replies(work, board.turn, 1, None)):
                continue
            LOG.warning("Stalemate avoided: %s -> %s", chosen, move)
            return move
        finally:
            work.pop()
    return chosen


def queen_guard(board, chosen, alternatives, deadline):
    """Check all exposed queens, including those left hanging by a different piece."""
    from search.tactical_kernels import balance, quiet, see
    from search.mate_search import forced_mate
    side = board.turn
    queens = board.queens & board.occupied_co[side]
    if not queens or material(board, side) < 3:
        return chosen, False
    now = time.monotonic()
    stop = now + .025
    if deadline is not None:
        stop = max(now + .004, min(stop, deadline))
    try:
        if (kernels.standard(board) and hasattr(kernels.backend, 'queen_choice')
                and 0 <= board.halfmove_clock <= 150):
            result = kernels.backend.queen_choice(
                kernels.reversible_keys(board), board.halfmove_clock, _raw(chosen),
                lambda: (_raw(m) for m in alternatives()), kernels.remaining(stop))
            if result is not None:
                raw, proven = result
                move = chess.Move(*raw)
                if move != chosen:
                    LOG.info("Queen safety: %s -> %s", chosen, move)
                return move, proven
        work = board.copy()
        work.push(chosen)
        if work.is_game_over() or work.is_repetition(3) or work.is_fifty_moves():
            return chosen, False
        exposed = native_eval(work, 'exposed_queen', deadline=stop)
        if exposed is None:
            replies = work.generate_legal_captures(to_mask=work.queens & work.occupied_co[side])
            exposed = any(see(work, reply, stop) >= 300 for reply in replies)
        if not exposed:
            return chosen, False
        initial = balance(board)
        # A sacrifice is sound if every reply allows a proven mating continuation.
        proof_stop = min(stop, time.monotonic() + .010)
        from search.attack_patterns import prove_attack
        if prove_attack(board, chosen, 7, proof_stop):
            return chosen, True
        settled = -quiet(work, depth=4, deadline=stop)
        # Promotion can mask the loss of an existing queen. Look for an
        # intermezzo with check that preserves it and still wins material.
        intermezzo = settled >= initial - 200
        if intermezzo and chosen.promotion != chess.QUEEN:
            return chosen, False
        work.pop()
        candidates = work.legal_moves if intermezzo else alternatives()
        for move in candidates:
            if time.monotonic() >= stop:
                break
            if move == chosen:
                continue
            if intermezzo and (not (queens & chess.BB_SQUARES[move.from_square])
                               or not work.gives_check(move)):
                continue
            work.push(move)
            try:
                if work.is_checkmate():
                    return move, False
                if intermezzo and any(work.generate_legal_captures(to_mask=work.queens & work.occupied_co[side])):
                    continue
                if (work.is_game_over() or work.is_repetition(2) or work.is_fifty_moves()
                        or -quiet(work, depth=4, deadline=stop) < (settled + 300 if intermezzo else initial - 100)
                        or forced_mate(work, 3, stop) or time.monotonic() >= stop):
                    continue
                LOG.info("Queen safety: %s -> %s", chosen, move)
                return move, False
            finally:
                work.pop()
    except TimeoutError:
        pass
    return chosen, False


def guard_checking_line(board, chosen, alternatives, deadline, cancel=None):
    """Veto a proven checking mate only after screening a replacement."""
    from search.mate_search import forcing_mate
    now = time.monotonic()
    stop = min(deadline - .003, now + .060)
    work = board.copy()

    def screen(move, limit):
        work.push(move)
        try:
            if work.is_checkmate():
                return 'win'
            if work.is_game_over() or work.is_repetition(3) or work.is_fifty_moves():
                return 'draw'
            threat = forcing_mate(work, 7, limit, cancel)
            if time.monotonic() >= limit or (cancel is not None and cancel.is_set()):
                return 'unknown'
            return threat[0] if threat else 'play'
        finally:
            work.pop()

    if stop - now < .004:
        return chosen
    if (kernels.standard(board) and hasattr(kernels.backend, 'screen_checks')
            and 0 <= board.halfmove_clock < 100 and getattr(forcing_mate, '__module__', None) == 'search.mate_search'):
        history = kernels.reversible_keys(board)
        ranked = [_raw(m) for m in alternatives()]
        left = stop - time.monotonic()
        if left <= 0:
            return chosen
        result = kernels.backend.screen_checks(
            history, board.halfmove_clock, _raw(chosen), ranked, left, cancel)
        if result is not None:
            return chess.Move(*result)
    attack = screen(chosen, now + (stop - now) * .50)
    if not isinstance(attack, chess.Move):
        return chosen

    # Search direct defenses before another branch with the same mating net.
    def defense_priority(move):
        work.push(move)
        try:
            if not work.is_legal(attack):
                return 2
            if work.attacks_mask(move.to_square) & chess.BB_SQUARES[attack.to_square]:
                return 1
            return 0
        finally:
            work.pop()

    fallback = chosen
    for move in sorted(alternatives(), key=defense_priority, reverse=True):
        if time.monotonic() >= stop or (cancel is not None and cancel.is_set()):
            break
        if move == chosen:
            continue
        result = screen(move, stop)
        if result in ('win', 'play'):
            return move
        if result == 'draw':
            fallback = move
    return fallback


def tactical_choice(board, chosen, alternatives, deadline=None, *, rejected=()):
    def ranked():
        return (m for m in alternatives() if m not in rejected)

    chosen, proven = queen_guard(board, chosen, ranked, deadline)
    if proven:
        return chosen
    move = _tactical_choice(board, chosen, alternatives, deadline, rejected=rejected)
    return prevent_stalemate(board, move)


def _tactical_choice(board, chosen, alternatives, deadline=None, *, rejected=()):
    """Check forcing replies, keeping the neural preference on inconclusive lines."""
    from search.tactical_kernels import balance, quiet, see
    from search.mate_search import forced_mate

    chosen = protected_move(board, chosen, alternatives, deadline, rejected=rejected)
    start = time.monotonic()
    stop = min(deadline, start + .035) if deadline is not None else start + .035
    if start >= stop:
        return chosen
    if (kernels.standard(board) and hasattr(kernels.backend, 'tactical_choice')
            and 0 <= board.halfmove_clock <= 150):
        def candidates():
            return ((_raw(m), m in rejected) for m in alternatives())
        try:
            result = kernels.backend.tactical_choice(
                kernels.history(board, 10), board.halfmove_clock, _raw(chosen),
                candidates, kernels.remaining(stop))
        except TimeoutError:
            return chosen
        if result is not None:
            return chess.Move(*result)
    work = board.copy()
    initial = balance(work)

    def evaluate(candidate):
        if time.monotonic() >= stop:
            raise TimeoutError
        work.push(candidate)
        try:
            if work.is_checkmate():
                return 30000
            if work.is_game_over() or work.is_repetition(3) or work.is_fifty_moves():
                return None
            threat = forced_mate(work, 3, stop)
            if threat:
                return -30000
            if time.monotonic() >= stop:
                raise TimeoutError
            # Quiet checks can fork pieces without capturing on the first ply.
            # Score all legal evasions before treating one as a material threat.
            if not work.is_check():
                for reply in list(work.legal_moves):
                    if time.monotonic() >= stop:
                        raise TimeoutError
                    if work.is_capture(reply) or not work.gives_check(reply):
                        continue
                    work.push(reply)
                    try:
                        score = quiet(work, depth=3, deadline=stop)
                    finally:
                        work.pop()
                    if score <= initial - 300:
                        return score
            # A quiet position with no profitable enemy capture needs no extension.
            if not work.is_check() and -balance(work) >= initial and not any(see(work, m, stop) > 0
                    for m in work.legal_moves if work.is_capture(m) or m.promotion):
                return -balance(work)
            return -quiet(work, depth=4, deadline=stop)
        finally:
            work.pop()

    best = chosen
    fallback = None
    try:
        score = evaluate(chosen)
        if score is None or score > initial - 300:
            return chosen
        # Avoid overriding a speculative sacrifice for a marginal material gain.
        for candidate in alternatives():
            if candidate == chosen or (candidate in rejected and score > -30000):
                continue
            value = evaluate(candidate)
            if value is None:
                if score == -30000 and fallback is None:
                    fallback = candidate
                continue
            if value >= score + 300 and (score == -30000 or value >= initial - 100):
                best, score = candidate, value
                if score >= initial - 100:
                    break
    except TimeoutError:
        pass
    return fallback if best == chosen and fallback is not None else best


def verify_finish(board, chosen, alternatives, static_value, deadline, stats, cancel=None):
    """Check claimable draws one reply ahead and costly exchanges outside the policy tree."""
    from search.tactical_kernels import balance, quiet
    from search.mate_search import forced_mate

    stop = time.monotonic() + .03
    if deadline is not None:
        stop = min(stop, deadline - .012)
    table = getattr(static_value, 'native_table', None)
    if (kernels.standard(board) and hasattr(kernels.backend, 'verify_conversion')
            and isinstance(table, kernels.backend.Predictions) and 0 <= board.halfmove_clock < 100):
        try:
            raw = kernels.backend.verify_conversion(
                kernels.reversible_keys(board), board.halfmove_clock, _raw(chosen),
                [_raw(m) for m in alternatives()], table, kernels.remaining(stop), cancel)
        except TimeoutError:
            return chosen
        if raw is not None:
            return chess.Move(*raw)
    work = board.copy()
    initial = balance(board)

    def check_time():
        if time.monotonic() >= stop or (cancel is not None and cancel.is_set()):
            raise TimeoutError

    def draw():
        return (work.is_stalemate() or work.is_insufficient_material()
                or (work.halfmove_clock >= 7 and work.can_claim_threefold_repetition())
                or (work.halfmove_clock >= 99 and work.can_claim_fifty_moves()))

    try:
        check_time()
        work.push(chosen)
        if work.is_checkmate():
            return chosen
        claim = draw()
        check_time()
        if not claim and static_value(work) >= 0:
            return chosen
        loss = not claim and -quiet(work, depth=4, deadline=stop) <= initial - 200
        work.pop()
        check_time()
        confidence = static_value(work)
        if confidence < .35 or (not claim and not loss and confidence < .70):
            return chosen
        stats['finish_checks'] = stats.get('finish_checks', 0) + 1
        best, threshold = chosen, .35 if claim else 0
        def priority(m):
            return (m.promotion or 0, not claim and board.gives_check(m))
        for move in sorted(alternatives(), key=priority, reverse=True)[:8]:
            check_time()
            if move == chosen:
                continue
            work.push(move)
            try:
                if work.is_checkmate():
                    return move
                if draw() or work.is_repetition(2):
                    continue
                # On disagreement alone require a forcing line winning material.
                if not claim and not loss and not work.is_check():
                    continue
                floor = initial - 100 if claim or loss else initial + 200
                if -quiet(work, depth=4, deadline=stop) < floor:
                    continue
                check_time()
                value = static_value(work)
                if value > threshold and not forced_mate(work, 3, stop):
                    check_time()
                    best, threshold = move, value
                    if move.promotion == chess.QUEEN and value >= .65:
                        return move
            finally:
                work.pop()
    except TimeoutError:
        return chosen
    return best
