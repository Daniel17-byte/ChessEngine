"""Bounded defensive second opinion for competitive MCTS."""
import time

import chess

from search.tactical_kernels import balance, gain, quiet, see
from search.alpha_beta import Search
from search import tactical_kernels as kernels
from search.opponent import reply_width
from search.attack_patterns import patterns, prove_attack, snapshot
from search.native_search import adaptive
from search.mate_search import forced_mate
from search.structure import positional
from search.mobility import defenses, inactivity, pawn_attacks, trap_threats, trapped
from search.endgames import table_value


def _raw_moves(moves):
    return [(m.from_square, m.to_square, m.promotion) for m in moves]


def knight_fork(board, move):
    """Include quiet forks of two pieces even outside the policy shortlist."""
    if not chess.BB_SQUARES[move.from_square] & board.knights:
        return False
    targets = chess.BB_KNIGHT_ATTACKS[move.to_square] & board.occupied_co[not board.turn]
    return (targets & ~board.pawns).bit_count() >= 2


def pressure(board, color):
    """Count attacked king-ring squares and distinct non-pawn attackers."""
    raw = kernels.evaluation(board, 'pressure', color)
    if raw is not None:
        return raw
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
    raw = kernels.evaluation(board, 'winning_captures', deadline=deadline)
    if raw is not None:
        return {chess.Move(*m): score for m, score in raw}
    result = {}
    for move in list(board.generate_legal_captures()):
        gain = see(board, move, deadline)
        if gain > 0:
            result[move] = gain
    return result


def battery(board, move):
    """A heavy piece joins a supported invasion on the defender's back rank."""
    side = board.turn
    rank = chess.BB_RANK_1 if not side else chess.BB_RANK_8
    heavy = board.rooks | board.queens
    return bool(chess.BB_SQUARES[move.from_square] & heavy
                and chess.BB_SQUARES[move.to_square] & rank
                and board.attackers_mask(side, move.to_square) & heavy
                & ~chess.BB_SQUARES[move.from_square])


def counterplay(board, move, deadline):
    """A profitable exchange is not a safe tie-breaker under forcing counterplay."""
    if (kernels.standard(board) and hasattr(kernels.backend, 'counterplay')
            and 0 <= board.halfmove_clock < 100 and deadline is not None):
        result = kernels.backend.counterplay(kernels.history(board, 1), board.halfmove_clock,
                                             (move.from_square, move.to_square, move.promotion),
                                             deadline - time.monotonic())
        if result is not None:
            reason, reply = result
            return chess.Move(*reply).uci() if reply else reason or None
    return _portable_counterplay(board, move, deadline)


def _portable_counterplay(board, move, deadline):
    side = board.turn
    board.push(move)
    try:
        if board.is_game_over() or board.is_repetition(3):
            return "terminal"
        if pressure(board, side) >= 3:
            return "king_pressure"
        for reply in board.legal_moves:
            if time.monotonic() >= deadline:
                return "incomplete"
            if battery(board, reply):
                return reply.uci()
            if board.gives_check(reply):
                board.push(reply)
                try:
                    if board.legal_moves.count() <= 2 or pressure(board, side) >= 3:
                        return reply.uci()
                finally:
                    board.pop()
        return None
    finally:
        board.pop()


def fork_gain(board, square, targets, deadline):
    """After a fork, bound the gain over every legal defense, including checks."""
    # Keep python-chess for possible automatic 5-fold and 75-move draws.
    if kernels.standard(board) and hasattr(kernels.backend, 'fork') and 0 <= board.halfmove_clock < 15:
        result = kernels.backend.fork([kernels.key(board)], board.halfmove_clock,
                                      square, targets, kernels.remaining(deadline))
        if result is not None:
            return result
    mask = chess.BB_SQUARES[square]
    worst = float("inf")
    for reply in list(board.legal_moves):
        if time.monotonic() >= deadline:
            raise TimeoutError
        cost = gain(board, reply)
        board.push(reply)
        try:
            if not (board.occupied_co[board.turn] & mask) or board.is_game_over():
                return 0
            remaining = targets & ~chess.BB_SQUARES[reply.from_square]
            captures = list(board.generate_legal_captures(from_mask=mask, to_mask=remaining))
            best = max((see(board, m, deadline) for m in captures), default=0)
            worst = min(worst, best - cost)
            if worst <= 0:
                return 0
        finally:
            board.pop()
    return 0 if worst == float("inf") else worst


def attacking_moves(board, ranked, deadline, forks, motifs):
    """Order forcing ideas, including quiet mate threats, independently of prior."""
    # Beyond 13 reversible plies, a defense can trigger an automatic fivefold
    # draw. Keep the path-aware reference for those positions.
    if (kernels.standard(board) and hasattr(kernels.backend, 'scan_attacks')
            and 0 <= board.halfmove_clock < 14 and isinstance(ranked, (list, tuple))):
        raw = [(m.from_square, m.to_square, m.promotion) for m in ranked]
        result = kernels.backend.scan_attacks(kernels.key(board), raw, deadline - time.monotonic())
        if result is not None:
            attacks = {}
            for index, labels, net, weight in result:
                move = ranked[index]
                if labels:
                    motifs[move.uci()] = labels
                if net:
                    forks[move.uci()] = net
                attacks[move] = weight
            return attacks
    return _portable_attacks(board, ranked, deadline, forks, motifs)


def _portable_attacks(board, ranked, deadline, forks, motifs):
    enemy = not board.turn
    ring = chess.BB_KING_ATTACKS[board.king(enemy)]
    result = {}
    before = snapshot(board)
    for move in ranked:
        if time.monotonic() >= deadline:
            break
        captured = board.piece_type_at(move.to_square)
        board.push(move)
        try:
            labels = patterns(board, move, before, captured)
            if labels:
                motifs[move.uci()] = labels
                result[move] = 4 if "king_sacrifice" in labels else 3
            attacks = board.attacks_mask(move.to_square)
            targets = attacks & board.occupied_co[enemy] & ~board.pawns
            if targets.bit_count() >= 2:
                try:
                    net = fork_gain(board, move.to_square, targets, deadline)
                except TimeoutError:
                    break
                if net > 0:
                    forks[move.uci()] = net
                    result[move] = 6
                    continue
            if board.is_check():
                if (attacks & chess.BB_SQUARES[board.king(enemy)]
                        and board.is_attacked_by(enemy, move.to_square)
                        and board.piece_type_at(move.to_square) in (chess.QUEEN, chess.ROOK)
                        and board.legal_moves.count() <= 2):
                    motifs.setdefault(move.uci(), []).append("king_sacrifice")
                    result[move] = 5
                    continue
                result[move] = 4 if board.legal_moves.count() <= 2 else max(2, result.get(move, 0))

            elif attacks & ring:
                board.push(chess.Move.null())
                try:
                    if forced_mate(board, 1, deadline):
                        result[move] = 5
                finally:
                    board.pop()
        finally:
            board.pop()
    return result


def adaptive_width(board, motifs, *, clock_ms=None, post_book=False):
    """Target for the timed root review, independent of the simulation count."""
    sacrifice = any("king_sacrifice" in labels for labels in motifs.values())
    result = kernels.evaluation(board, 'review_width', board.fullmove_number, sacrifice,
                                post_book, clock_ms)
    if result is not None:
        return result
    if clock_ms is not None and clock_ms < 15000:
        return (4 if clock_ms < 5000 else 6), "time_pressure"
    if sacrifice:
        return 18, "sacrifice"
    if board.is_check() or pressure(board, board.turn) >= 3:
        return 16, "king_defense"
    if pressure(board, not board.turn) >= 3:
        return 16, "king_attack"
    if board.occupied.bit_count() <= 10:
        return 6, "endgame"
    if post_book:
        return 16, "post_book"
    if board.fullmove_number >= 12 and (board.occupied & ~(board.pawns | board.kings)).bit_count() >= 5:
        return 12, "middlegame"
    return 8, "quiet"


def advanced_passer(board, move):
    """Pawn reaching the sixth or seventh rank with no opposing pawn ahead."""
    if board.piece_type_at(move.from_square) != chess.PAWN or move.promotion:
        return False
    square = move.to_square
    rank = chess.square_rank(square if board.turn else chess.square_mirror(square))
    if rank < 5:
        return False
    lane = chess.BB_SQUARES[square]
    lane |= chess.shift_left(lane) | chess.shift_right(lane)
    shift = chess.shift_up if board.turn else chess.shift_down
    enemies = board.pawns & board.occupied_co[not board.turn]
    while lane:
        lane = shift(lane)
        if lane & enemies:
            return False
    return True


def tactical_pool(board, ranked, deadline, stats, *, clock_ms=None, post_book=False):
    """Reserve places for profitable exchanges and escapes from material threats."""
    own = winning_captures(board, deadline)
    threats = {}
    if not board.is_check():
        other = board.copy(stack=False)
        other.push(chess.Move.null())
        threats = winning_captures(other, deadline)
    stats['captures'] = {m.uci(): v for m, v in own.items()}
    stats['threats'] = {m.uci(): v for m, v in threats.items()}
    forks = {}
    motifs = {}
    attacks = attacking_moves(board, ranked, deadline, forks, motifs)
    stats["motifs"] = motifs
    stats["forks"] = forks
    stats["attacks"] = {m.uci(): v for m, v in attacks.items()}
    targets = {m.to_square for m in threats}
    width, phase = adaptive_width(board, motifs, clock_ms=clock_ms, post_book=post_book)
    stats.update(target_n=width, width_reason=phase)
    width = min(width, stats.get("review_cap", width))
    if kernels.standard(board) and hasattr(kernels.backend, 'review_pool') and width >= 0:
        def raw(m):
            return m.from_square, m.to_square, m.promotion
        chosen = kernels.backend.review_pool(
            kernels.key(board), [raw(m) for m in ranked], [(raw(m), v) for m, v in own.items()],
            sum(chess.BB_SQUARES[sq] for sq in targets), [(raw(m), v) for m, v in attacks.items()], width)
        return [chess.Move(*m) for m in chosen]
    return _portable_pool(board, ranked, own, targets, attacks, forks, width)


def _portable_pool(board, ranked, own, targets, attacks, forks, width):
    # Never discard a profitable exchange, verified fork or direct mate threat.
    mandatory = list(dict.fromkeys([ranked[0], *sorted(own, key=own.get, reverse=True),
                    *(m for m in attacks if m.uci() in forks or attacks[m] == 5)]))
    passers = [m for m in ranked if advanced_passer(board, m)]
    mandatory.extend(m for m in passers if m not in mandatory)
    priority = sorted(attacks, key=attacks.get, reverse=True)[:2]
    rescues = [m for m in ranked if m.from_square in targets or m.promotion][:2]
    lead = min(5, max(2, width // 2))
    pool = list(dict.fromkeys(ranked[:1] + mandatory + ranked[1:lead] + rescues + priority + ranked))
    selected = set(pool[:max(width, len(mandatory))])
    return [m for m in dict.fromkeys(ranked + mandatory) if m in selected]


def pawn_options(board, moves, deadline):
    """Compare net gains after exchanges, including pieces outside the shortlist."""
    if (kernels.standard(board) and hasattr(kernels.backend, 'pawn_options')
            and 0 <= board.halfmove_clock < 100 and deadline is not None):
        moves = list(moves)
        raw = [(m.from_square, m.to_square, m.promotion) for m in moves]
        result = kernels.backend.pawn_options(kernels.history(board, 6), board.halfmove_clock,
                                              raw, kernels.remaining(deadline))
        if result is not None:
            candidates = [chess.Move(*m) for m, _ in result]
            return candidates, {m: delta for m, (_, delta) in zip(candidates, result) if delta is not None}
    return _portable_pawn_options(board, moves, deadline)


def _portable_pawn_options(board, moves, deadline):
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
            try:
                delta = -quiet(board, depth=depth, deadline=deadline) - start
            except TimeoutError:
                break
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
    motifs = stats.get("motifs", {})
    proof = None
    if (kernels.standard(board) and hasattr(kernels.backend, 'review_mate')
            and 0 <= board.halfmove_clock < 100 and deadline - now >= .05):
        stop = now + min(.03, (deadline - now) * .08)
        attacks = stats.get('attacks', {})
        ideas = [(raw, 'king_sacrifice' in motifs.get(m.uci(), ()) or attacks.get(m.uci()) == 5,
                  m.uci() in motifs) for m, raw in zip(moves, _raw_moves(moves))]
        try:
            proof = kernels.backend.review_mate(kernels.history(board, 9), board.halfmove_clock,
                                                 ideas, kernels.remaining(stop), cancel)
        except TimeoutError:
            proof = (None, 0)
        if proof and proof[0] is not None:
            move = moves[proof[0]]
            stats.update(reason="forced_mate", choice=move.uci(), mate_within=proof[1])
            return move
    if proof is None and deadline - now >= .05:
        forcing = [m for m in moves if ("king_sacrifice" in motifs.get(m.uci(), ())
                   or (board.gives_check(m) and (m.uci() in motifs or board.is_capture(m)
                       or board.is_attacked_by(not side, m.to_square)))
                   or stats.get("attacks", {}).get(m.uci()) == 5)]
        if forcing and deadline - now >= .05:
            stop = now + min(.03, (deadline - now) * .08)
            for plies in (5, 7, 9):
                for move in forcing:
                    if time.monotonic() >= stop:
                        break
                    if prove_attack(work, move, plies, stop, cancel):
                        stats.update(reason="forced_mate", choice=move.uci(), mate_within=(plies+1)//2)
                        return move
    now = time.monotonic()
    if deadline - now >= .05:
        try:
            moves, changes = pawn_options(work, moves, min(deadline, now + .025))
        except TimeoutError:
            pass
    stats["pawn_candidates"] = len(moves) - stats["top_n"]
    stats["material"] = {m.uci(): v for m, v in changes.items()}
    risky = {}
    guard_stop = min(deadline, time.monotonic() + .008)
    for move in moves:
        if changes.get(move, 0) > 0 and board.is_capture(move):
            threat = counterplay(work, move, guard_stop)
            if threat:
                risky[move] = threat
    stats["counterplay"] = {m.uci(): reason for m, reason in risky.items()}
    exposed = set()
    if deadline - time.monotonic() > .025:
        try:
            threats = trap_threats(board, deadline)
            if threats:
                raw = kernels.evaluation(board, 'rescue_moves',
                                         [((m.from_square, m.to_square, m.promotion), sq)
                                          for m, sq in threats], deadline=deadline)
                options = defenses(board, threats, deadline) if raw is None else (chess.Move(*m) for m in raw)
                rescues = list(dict.fromkeys(options))[:3]
                moves = list(dict.fromkeys([*moves, *rescues]))
                stats["trap_threats"] = [push.uci() for push, _ in threats]
            native_exposed = None
            if kernels.standard(board) and hasattr(kernels.backend, 'review_exposure'):
                native_exposed = kernels.backend.review_exposure(
                    kernels.key(board), _raw_moves(moves), kernels.remaining(deadline))
                if native_exposed is not None:
                    exposed.update(chess.Move(*m) for m in native_exposed)
            # Recompute after each candidate: a move may block an escape
            # that was still open in the original position.
            for move in moves if native_exposed is None else ():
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
    prior_attack = None
    attacks = stats.get("attacks", {})
    prior_safe = None
    votes = stats.get("root", {})
    prior_refutation = None
    initial_balance = balance(board)
    preserve_passer = advanced_passer(board, moves[0])

    base_cache = getattr(engine, "_review_base", {})

    net = engine._review_net(board) if hasattr(engine, '_review_net') else None

    def prediction(b, value_only=False):
        key = engine._position_key(b)
        if net is not None:
            kernels.remaining(deadline)
            return engine._review_prediction(net, key, value_only)
        if key in base_cache:
            return base_cache[key][1] if value_only else base_cache[key]
        if key not in engine._cache:
            if time.monotonic() >= deadline:
                raise TimeoutError
            engine._evaluate_batch([(b, key)])
        return engine._cache[key][1] if value_only else engine._cache[key]

    profile = getattr(engine, "opponent_profile", {})
    review_seconds = deadline - time.monotonic()
    worst = stats.get("worst", {})
    previous_replies = {}
    scanned = {}

    def candidates(b, ply):
        if b.is_check():
            return list(b.legal_moves)
        policy, _ = prediction(b)
        ranked = sorted(policy, key=policy.get, reverse=True)
        if ply == 1:
            root_move = b.peek().uci()
            # Scan the legal board even if the policy omitted a reply.
            legal = list(b.legal_moves)
            ranked.extend(m for m in legal if m not in policy)
            suspect = worst.get(root_move)
            if suspect:
                reply = chess.Move.from_uci(suspect[0])
                if reply in legal:
                    ranked.remove(reply)
                    ranked.insert(0, reply)
            if root_move not in scanned:
                motifs, forks = {}, {}
                ideas = attacking_moves(b, legal, min(deadline, time.monotonic() + .002),
                                        forks, motifs)
                scanned[root_move] = sorted(ideas, key=ideas.get, reverse=True)[:3]
                if scanned[root_move]:
                    stats.setdefault("opponent_tactics", {})[root_move] = [
                        m.uci() for m in scanned[root_move]]

        width = 3
        if ply == 1:
            width = reply_width(profile, max(danger, pressure(b, side)),
                                root_move in worst or bool(scanned[root_move]),
                                review_seconds, getattr(engine, "clock_ms", None))
        if kernels.standard(b) and hasattr(kernels.backend, 'review_replies'):
            raw = kernels.backend.review_replies(
                kernels.key(b), _raw_moves(ranked), width, ply == 1, side, danger,
                _raw_moves(scanned[root_move]) if ply == 1 else [])
            if raw is not None:
                kernels.remaining(deadline)
                if ply == 1:
                    stats.setdefault("reply_widths", {})[root_move] = len(raw)
                return [chess.Move(*m) for m in raw]
        ring = chess.BB_KING_ATTACKS[b.king(side)]
        pushes = set(pawn_attacks(b)) if ply == 1 else set()
        result = ranked[:width]
        for move in ranked[width:]:
            if (move in pushes or move.promotion or b.gives_check(move)
                    or (ply == 1 and (knight_fork(b, move) or battery(b, move)
                                      or (b.piece_type_at(move.from_square) == chess.PAWN
                                          and chess.square_rank(move.to_square) == (6 if b.turn else 1))))
                    or (b.is_capture(move) and see(b, move, deadline) >= 100)):
                result.append(move)
            elif ply == 1 and danger >= 3:
                b.push(move)
                try:
                    if b.attacks_mask(move.to_square) & ring and pressure(b, side) > danger:
                        result.append(move)
                finally:
                    b.pop()
        if ply == 1:
            result.extend(m for m in scanned[root_move] if m not in result)
            stats.setdefault("reply_widths", {})[root_move] = len(result)
        return result

    def evaluate(b):
        sign = 1 if b.turn == side else -1
        value = prediction(b, value_only=True)
        if (kernels.standard(b) and hasattr(kernels.backend, 'review_leaf')
                and 0 <= b.halfmove_clock <= 150):
            score = kernels.backend.review_leaf(
                kernels.history(b, 5), b.halfmove_clock, b.peek().to_square if b.move_stack else None,
                side, float(value), initial_balance, kernels.remaining(deadline))
            if score is not None:
                return score
        exchange = b.halfmove_clock == 0 and b.move_stack and any(
            b.generate_legal_captures(to_mask=chess.BB_SQUARES[b.peek().to_square]))
        tactical = quiet(b, depth=5 if exchange else 3, deadline=deadline)
        score = kernels.evaluation(b, 'review_score', side, float(value), tactical,
                                   initial_balance, deadline=deadline)
        if score is not None:
            return score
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
    if kernels.standard(board) and hasattr(kernels.backend, 'review_iterations'):
        engine.last_native_review = True
        choice = kernels.backend.review_iterations(
            search, moves, stats, changes, risky, exposed,
            (danger, initial_balance, preserve_passer, extended), deadline, time.monotonic, cancel)
        if net is not None:
            stats['native_coreml_evals'] = net.calls
        return choice
    max_depth = 7 if stats.get("backend") == "coreml" else (5 if extended else 4)
    for depth in range(2, max_depth + 1):
        scores = {}
        replies = {}
        try:
            for move in moves:
                work.push(move)
                try:
                    scores[move], replies[move] = search.run(depth - 1)
                finally:
                    work.pop()
        except TimeoutError:
            if cancel is not None and cancel.is_set():
                raise
            break
        if time.monotonic() >= deadline:
            break
        # Penalize only when two complete minimax passes agree with the
        # dangerous MCTS reply. Never turn a single noisy leaf into a veto.
        confirmed = {}
        for move, reply in replies.items():
            threat = worst.get(move.uci())
            if (depth >= 3 and threat and reply and reply == previous_replies.get(move)
                    and reply.uci() == threat[0] and abs(scores[move]) < .9
                    and scores[move] < votes.get(move.uci(), (0, -1))[1] - .08):
                penalty = min(.12, max(0., scores[move] - threat[1]) * .35)
                if penalty:
                    scores[move] -= penalty
                    confirmed[move.uci()] = reply.uci()
        previous_replies = replies
        stats["confirmed_replies"] = confirmed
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
        leader_visits, leader_q = votes.get(moves[0].uci(), (0, 0.))
        rival_visits, rival_q = votes.get(best.uci(), (0, 0.))
        unsupported = (leader_visits >= max(32, 4 * rival_visits)
                       and leader_q > rival_q + .05 and moves[0] not in risky
                       and changes.get(moves[0], 0) >= 0 and changes.get(best, 0) <= 0)
        forcing_leader = board.gives_check(moves[0]) and board.is_capture(moves[0])
        if (depth == 2 and (stats.get("backend") == "coreml" or unsupported or forcing_leader)
                and max(abs(scores[best]), abs(scores[moves[0]])) < 2):
            margin = float("inf")
        if depth >= 3 and board.is_capture(moves[0]) and danger >= 2:
            margin = .16
        # A single horizon reversal is weak evidence against a clean piece win.
        # Require consecutive completed depths unless the search proves an outcome.
        refutation = best if gap >= margin else None
        if (moves[0].uci() not in confirmed and moves[0] not in risky and changes.get(moves[0], 0) >= 300 and changes.get(best, 0) < 100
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
                if (move.uci() not in confirmed and changes.get(move, 0) >= 500 and move not in exposed and move not in risky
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
            alternatives = [m for m in moves[1:] if m in changes and m not in exposed and m not in risky and m.uci() not in confirmed
                            and changes[m] >= changes[moves[0]] + 100
                            and changes[m] >= 0 and abs(scores[m]) < .9
                            and scores[m] >= scores[moves[0]] - .025
                            and (changes[moves[0]] <= -100 or initial_balance < 0
                                 or changes[m] >= 300)]
            safe = max(alternatives, key=scores.get, default=None)
            if safe is not None and safe == prior_safe:
                choice = safe
        prior_safe = safe
        # Prefer sustained initiative in a close comparison. A check alone
        # never overrides a material win, a forced result or a defensive move.
        attack = None
        if (attacks and not preserve_passer and choice == moves[0] and danger < 3 and not board.is_check()
                and changes.get(choice, 0) <= 0 and abs(scores[choice]) < .90):
            options = [m for m in moves[1:] if m not in risky and m not in exposed and m.uci() not in confirmed
                       and attacks.get(m.uci(), 0) > max(1, attacks.get(choice.uci(), 0))
                       and changes.get(m, -10000) >= 0 and abs(scores[m]) < .9
                       and scores[m] >= scores[choice] - (
                           .10 if stats.get("forks", {}).get(m.uci(), 0) >= 300 else .025)]
            attack = max(options, key=lambda m: scores[m] + .01 * attacks[m.uci()], default=None)
            if (depth >= 3 and attack and attack == prior_attack
                    and (not leader_visits or votes.get(attack.uci(), (0, -2.))[1] >= leader_q - .05)):
                choice = attack
        prior_attack = attack
        stats["pawn_override"] = safe is not None and choice == safe
        stats["scores"] = {m.uci(): round(v, 3) for m, v in scores.items()}
        stats["reason"] = ("visits" if choice == moves[0] else
                           "material" if stats["pawn_override"] or choice != best else "search")
        if choice == attack:
            stats["reason"] = "initiative"
        stats.update(depth=depth, gap=round(gap, 3), choice=choice.uci())
        stats.setdefault("widths", []).append(len(moves))
        # Narrow only after a complete comparison. Preserve the original
        # vote, a pending tactical confirmation and the strongest challenger.
        limit = {2: 10, 3: 6, 4: 3}.get(depth, 2)
        # Under a short clock, finish a third ply on the leading lines
        # rather than discarding an unfinished comparison of ten moves.
        if depth == 2 and extended and deadline - time.monotonic() < .25:
            limit = 5
        if depth == 3 and (len(moves) <= 5 or deadline - time.monotonic() < .55):
            limit = 3
        if len(moves) > limit:
            ranked = sorted(moves[1:], key=scores.get, reverse=True)
            keep = [moves[0], choice, safe, attack, best]
            if depth in (2, 3):
                keep.extend(m for m in ranked if changes.get(m, 0) >= 500
                            and m not in risky and votes.get(m.uci(), (0,))[0] >= 64)
            if depth == 2:
                keep.extend(m for m in ranked if m.uci() in stats.get("forks", {})
                            or "king_sacrifice" in motifs.get(m.uci(), ()))
            protected = list(dict.fromkeys(m for m in keep if m is not None))
            moves = list(dict.fromkeys(protected + ranked))[:max(limit, len(protected))]
    return choice
