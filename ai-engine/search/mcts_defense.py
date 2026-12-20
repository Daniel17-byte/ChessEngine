"""Bounded defensive second opinion for competitive MCTS."""
import time

import chess

from fastgame.tactics import balance, quiet, see
from search.alpha_beta import Search
from search.native_search import adaptive
from search.structure import positional
from search.mobility import defenses, inactivity, pawn_attacks, trap_threats, trapped
from search.endgames import table_value


def knight_fork(board, move):
    """Include quiet forks of two pieces even outside the policy shortlist."""
    if not chess.BB_SQUARES[move.from_square] & board.knights:
        return False
    targets = chess.BB_KNIGHT_ATTACKS[move.to_square] & board.occupied_co[not board.turn]
    return (targets & ~board.pawns).bit_count() >= 2


def pressure(board, color):
    """Count attacked king-ring squares and distinct non-pawn attackers."""
    if adaptive:
        return adaptive.king_pressure(board, color)
    king = board.king(color)
    if king is None:
        return 0
    ring = chess.BB_KING_ATTACKS[king] | chess.BB_SQUARES[king]
    attackers = hits = 0
    for square in chess.scan_forward(ring):
        mask = board.attackers_mask(not color, square)
        hits += bool(mask)
        attackers |= mask
    return hits + (attackers & ~(board.pawns | board.kings)).bit_count()


def winning_captures(board, deadline):
    """Scan legal captures independently of policy, including en passant."""
    result = {}
    for move in list(board.generate_legal_captures()):
        gain = see(board, move, deadline)
        if gain > 0:
            result[move] = gain
    return result


def tactical_pool(board, ranked, deadline, stats):
    """Reserve places for profitable exchanges and escapes from material threats."""
    own = winning_captures(board, deadline)
    threats = {}
    if not board.is_check():
        other = board.copy(stack=False)
        other.push(chess.Move.null())
        threats = winning_captures(other, deadline)
    stats['captures'] = {m.uci(): v for m, v in own.items()}
    stats['threats'] = {m.uci(): v for m, v in threats.items()}
    targets = {m.to_square for m in threats}
    width = 12 if board.is_check() or len(targets) > 1 else (8 if own or targets else 5)
    extras = sorted(own, key=own.get, reverse=True)
    for move in ranked:
        if len(set(ranked[:5] + extras)) >= width:
            break
        if move.from_square in targets or move.promotion or knight_fork(board, move):
            extras.append(move)
    mandatory = list(dict.fromkeys(ranked[:5] + extras))
    return list(dict.fromkeys(mandatory + ranked[:width]))[:max(width, len(mandatory))]


def pawn_options(board, moves, deadline):
    """Compare net gains after exchanges, including pieces outside the shortlist."""
    start = balance(board)
    candidates = list(moves)
    for move in winning_captures(board, deadline):
        if move not in candidates:
            candidates.append(move)

    changes = {}
    for move in candidates:
        capture = board.is_capture(move)
        board.push(move)
        try:
            if board.is_game_over() or board.is_repetition(3) or board.is_fifty_moves():
                continue
            depth = 5 if capture else 3
            delta = -quiet(board, depth=depth, deadline=deadline) - start
            if abs(delta) < 2000:
                changes[move] = delta
        finally:
            board.pop()
    return candidates, changes


def review(engine, board, moves, deadline, stats):
    """Compare full windows at equal depth. Never commit a partial iteration."""
    side = board.turn
    work = board.copy()
    cancel = getattr(engine, 'cancel_event', None)
    danger = pressure(board, side)
    stats.update(pressure=danger, depth=0, initial=moves[0].uci(), top_n=len(moves))
    choice = moves[0]
    extended = len(moves) > 3
    changes = {}
    now = time.monotonic()
    if deadline - now >= .05:
        try:
            moves, changes = pawn_options(work, moves, min(deadline, now + .025))
        except TimeoutError:
            pass
    stats["pawn_candidates"] = len(moves) - stats["top_n"]
    stats["material"] = {m.uci(): v for m, v in changes.items()}
    exposed = set()
    if deadline - time.monotonic() > .025:
        try:
            threats = trap_threats(board, deadline)
            if threats:
                rescues = list(dict.fromkeys(defenses(board, threats, deadline)))[:3]
                moves = list(dict.fromkeys([*moves, *rescues]))
                stats["trap_threats"] = [push.uci() for push, _ in threats]
            # Recompute after each candidate: a move may block an escape
            # that was still open in the original position.
            for move in moves:
                if board.gives_check(move) or move.promotion:
                    continue
                work.push(move)
                try:
                    for push in pawn_attacks(work):
                        work.push(push)
                        try:
                            if trapped(work, deadline):
                                exposed.add(move)
                                break
                        finally:
                            work.pop()
                finally:
                    work.pop()
        except TimeoutError:
            return choice
    prior_safe = None
    votes = stats.get("root", {})
    prior_refutation = None
    initial_balance = balance(board)

    base_cache = getattr(engine, "_review_base", {})

    def prediction(b):
        key = engine._position_key(b)
        if key in base_cache:
            return base_cache[key]
        if key not in engine._cache:
            if time.monotonic() >= deadline:
                raise TimeoutError
            engine._evaluate_batch([(b, key)])
        return engine._cache[key]

    def candidates(b, ply):
        if b.is_check():
            return list(b.legal_moves)
        policy, _ = prediction(b)
        ranked = sorted(policy, key=policy.get, reverse=True)
        width = 5 if ply == 1 else 3
        ring = chess.BB_KING_ATTACKS[b.king(side)]
        pushes = set(pawn_attacks(b)) if ply == 1 else set()
        result = ranked[:width]
        for move in ranked[width:]:
            if (move in pushes or move.promotion or b.gives_check(move)
                    or (ply == 1 and knight_fork(b, move))
                    or (b.is_capture(move) and see(b, move, deadline) >= 100)):
                result.append(move)
            elif ply == 1 and danger >= 3:
                b.push(move)
                try:
                    if b.attacks_mask(move.to_square) & ring and pressure(b, side) > danger:
                        result.append(move)
                finally:
                    b.pop()
        return result

    def evaluate(b):
        sign = 1 if b.turn == side else -1
        _, value = prediction(b)
        exchange = b.halfmove_clock == 0 and b.move_stack and any(
            b.generate_legal_captures(to_mask=chess.BB_SQUARES[b.peek().to_square]))
        tactical = quiet(b, depth=5 if exchange else 3, deadline=deadline)
        if abs(tactical) >= 29000:
            return sign * (9 if tactical > 0 else -9)
        swing = max(-.35, min(.35, (tactical - balance(b)) * .00065))
        risk = min(.09, .015 * max(0, pressure(b, side) - 2))
        mobility = .24 if trapped(b, deadline) else inactivity(b, deadline)
        structure = positional(b) if side else -positional(b)
        # Credit settled gains even when the exchange ended before the horizon.
        settled = max(-.10, min(.10, (sign * balance(b) - initial_balance) * .0002))
        return sign * (value + swing - mobility) - risk + structure + settled

    search = Search(work, candidates, evaluate, deadline)
    search.table_probe = table_value
    search.cancel_event = cancel
    max_depth = 7 if stats.get("backend") == "coreml" else (5 if extended else 4)
    for depth in range(2, max_depth + 1):
        scores = {}
        try:
            for move in moves:
                work.push(move)
                try:
                    scores[move] = search.run(depth - 1)[0]
                finally:
                    work.pop()
        except TimeoutError:
            if cancel is not None and cancel.is_set():
                raise
            break
        if time.monotonic() >= deadline:
            break
        # Do not penalize forcing sacrifices or override proven outcomes.
        for move in exposed:
            if depth >= 3 and move in scores and abs(scores[move]) < .9:
                scores[move] -= .26
        best = max(scores, key=scores.get)
        gap = scores[best] - scores[moves[0]]
        # Only a decisive refutation may overturn the vote after a single reply.
        margin = .40 if depth == 2 else (.16 if danger >= 3 else .22)
        # Two plies miss the follow-up to a quiet threat. Keep the MCTS vote
        # until a deeper iteration confirms it, except for mate/tablebase scores.
        if depth == 2 and stats.get("backend") == "coreml" and max(abs(scores[best]), abs(scores[moves[0]])) < 2:
            margin = float("inf")
        if depth >= 3 and board.is_capture(moves[0]) and danger >= 2:
            margin = .16
        # A single horizon reversal is weak evidence against a clean piece win.
        # Require consecutive completed depths unless the search proves an outcome.
        refutation = best if gap >= margin else None
        if (changes.get(moves[0], 0) >= 300 and changes.get(best, 0) < 100
                and max(abs(scores[best]), abs(scores[moves[0]])) < 2
                and gap < .55):
            leader = votes.get(moves[0].uci(), (0,))[0]
            rival = votes.get(best.uci(), (0,))[0]
            if leader >= 4 * max(1, rival):
                margin = max(margin, .40)
            if refutation != prior_refutation:
                margin = float("inf")
        prior_refutation = refutation
        choice = best if gap >= margin else moves[0]
        # Prefer an immediate rook/queen win when both branches have real
        # MCTS support and similar Q. Do not chase material against a forced line.
        if (depth >= 3 and choice == moves[0] and danger < 2 and not board.is_check()
                and not board.gives_check(choice) and not choice.promotion
                and changes.get(choice) == 0 and abs(scores[choice]) < .9):
            count, q = votes.get(choice.uci(), (0, 0.))
            supported = []
            for move in moves[1:]:
                visits, value = votes.get(move.uci(), (0, 0.))
                if (changes.get(move, 0) >= 500 and move not in exposed
                        and visits >= max(64, count * .10) and value >= q - .05
                        and abs(scores[move]) < .9 and scores[move] >= scores[choice] - .25):
                    supported.append(move)
            if supported:
                choice = max(supported, key=scores.get)
        # Only break close neural ties after two consecutive complete comparisons.
        # Avoid replacing forcing sacrifices, exact outcomes or king defenses.
        safe = None
        if (choice == moves[0] and moves[0] in changes and danger < 3
                and not board.is_check() and not board.gives_check(moves[0])
                and not moves[0].promotion and abs(scores[moves[0]]) < .9):
            alternatives = [m for m in moves[1:] if m in changes and m not in exposed
                            and changes[m] >= changes[moves[0]] + 100
                            and changes[m] >= 0 and abs(scores[m]) < .9
                            and scores[m] >= scores[moves[0]] - .025
                            and (changes[moves[0]] <= -100 or initial_balance < 0
                                 or changes[m] >= 300)]
            safe = max(alternatives, key=scores.get, default=None)
            if safe is not None and safe == prior_safe:
                choice = safe
        prior_safe = safe
        stats["pawn_override"] = safe is not None and choice == safe
        stats["scores"] = {m.uci(): round(v, 3) for m, v in scores.items()}
        stats["reason"] = ("visits" if choice == moves[0] else
                           "material" if stats["pawn_override"] or choice != best else "search")
        stats.update(depth=depth, gap=round(gap, 3), choice=choice.uci())
        if depth == 3 and len(moves) > 3:
            # Keep the original vote and the two strongest verified alternatives.
            ranked = sorted(moves[1:], key=scores.get, reverse=True)
            if safe is not None:
                ranked = [safe] + [m for m in ranked if m != safe]
            moves = [moves[0], *ranked[:2]]
    return choice
