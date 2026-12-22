"""Cross-check native engine decisions with the portable implementations."""
import random
import chess
import numpy as np
import pytest
import torch

from search import attack_patterns, mcts_defense, mobility, repetition, structure, tactical_kernels
from search.mcts import MCTS

rust = pytest.importorskip("fastgame.mcts_rust")
pytestmark = pytest.mark.skipif(not hasattr(rust.Rollouts, "run"), reason="Rebuild Rust engine")


def positions():
    for fen in (
        '4k3/1p3ppb/p2q1n1p/P1pP4/2B4N/1PQ2P1P/6P1/6K1 w - - 1 28',
        'r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1',
        '7k/8/8/3pP3/4K3/8/8/8 w - d6 0 1',
        '4k3/P7/8/8/8/8/7p/4K3 w - - 0 1',
        '7k/6Q1/6K1/8/8/8/8/8 b - - 0 1',
    ):
        b = chess.Board(fen)
        yield b
        yield b.mirror()
    rng = random.Random(425)
    b = chess.Board()
    for i in range(320):
        if b.is_game_over():
            b.reset()
        b.push(rng.choice(list(b.legal_moves)))
        if i % 2:
            yield b.copy()


def evaluate(b):
    return (structure.positional(b), repetition.material(b, b.turn),
            tactical_kernels.balance(b), attack_patterns.snapshot(b),
            [mcts_defense.pressure(b, c) for c in chess.COLORS],
            list(mcts_defense.winning_captures(b, None).items()),
            mobility.inactivity(b), mobility.trapped(b),
            list(mobility.pawn_attacks(b)), mobility.trap_threats(b))


def test_tactical_parity(monkeypatch):
    boards = list(positions())
    original = [b.fen() for b in boards]
    monkeypatch.setattr(tactical_kernels, 'backend', None)
    monkeypatch.setattr(mcts_defense, 'adaptive', None)
    monkeypatch.setattr(mobility, 'adaptive', None)
    reference = [evaluate(b) for b in boards]
    monkeypatch.setattr(tactical_kernels, 'backend', rust)
    for board, expected in zip(boards, reference):
        assert evaluate(board) == expected, board.fen()
    assert [b.fen() for b in boards] == original


def test_minimax_parity():
    cy = pytest.importorskip('fastgame.game_eval')
    for board in positions():
        for side in chess.COLORS:
            assert rust.evaluate(tactical_kernels.key(board), side) == pytest.approx(
                cy.evaluate_board(board, side))


@pytest.mark.parametrize('arena', [False, True])
@pytest.mark.parametrize('budget,dynamic,competitive', [(513, True, False), (1024, False, True),
                                                        (4096, True, True)])
def test_controller_matches_reference(arena, budget, dynamic, competitive):
    pytest.importorskip('fastgame.board_encode')
    from core.chess_ai import inference_policy
    mapping = inference_policy.mapping

    class Fixed(torch.nn.Module):
        def forward(self, x):
            return torch.arange(len(mapping)).float().expand(len(x), -1) / 512, x[:, :1, 0, 0]

    b = chess.Board()
    for san in ('e4', 'c5', 'Nf3', 'd6', 'd4', 'cxd4', 'Nxd4', 'Nf6'):
        b.push_san(san)
    m = MCTS(Fixed(), torch.device('cpu'), mapping, list(mapping), None, batch_size=45)
    m.rust = rust
    m.rust_tree = m.rust_rollouts = m.rust_board = m.rust_tt = m.rust_pipeline = True
    m.arena = arena
    m.dynamic_batches = dynamic
    m.full_search = m.draw_on_threefold = True
    results = []
    for m.rust_control in (False, True):
        m.reset_tree()
        m._cache = m.new_cache()
        m.clear_cache()
        root = m._acquire_root(b)
        trace = []
        visits = m._run_simulations(root, b, budget, float('inf'), competitive=competitive,
                                    on_batch=lambda n: trace.append(n.visit_count))
        assert m.last_native_control == m.rust_control
        results.append((visits, trace, m.last_exploration, m.last_batch_sizes, m.last_q_batches,
                        m.cache_hits, m.cache_misses, m.last_locked, m.last_puct,
                        [(c.move, c.visit_count, c.total_value) for c in root.children]))
    assert results[0] == results[1]


def test_forcing_moves_and_review_score(monkeypatch):
    monkeypatch.setattr(tactical_kernels, 'backend', None)
    for b in positions():
        key = tactical_kernels.key(b)
        captures = {m: tactical_kernels.see(b, m) for m in b.generate_legal_captures()}
        rank = chess.BB_RANK_7 if b.turn else chess.BB_RANK_2
        noisy = (b.is_check() or bool(b.pieces_mask(chess.PAWN, b.turn) & rank)
                 or any(g >= 150 for g in captures.values()))
        assert rust.horizon(key) == noisy, b.fen()
        for reply in (True, False):
            pushes = set(mobility.pawn_attacks(b))
            forcing = {m for m in b.legal_moves if (reply and (m in pushes or m.promotion))
                       or b.gives_check(m) or captures.get(m, 0) >= (100 if reply else 300)}
            assert {chess.Move(*m) for m in rust.forcing_moves(key, reply)} == forcing, b.fen()
        cp = tactical_kernels.balance(b)
        penalty = .24 if mobility.trapped(b) else mobility.inactivity(b)
        for side in chess.COLORS:
            sign = 1 if b.turn == side else -1
            risk = min(.09, .015 * max(0, mcts_defense.pressure(b, side) - 2))
            settled = max(-.10, min(.10, (sign * cp - 100) * .0002))
            positional = structure.positional(b) * (1 if side else -1)
            for tactical in (-30000, -90, 200, 30000):
                swing = max(-.35, min(.35, (tactical - cp) * .00065))
                expected = sign * (.25 + swing - penalty) - risk + positional + settled
                if abs(tactical) >= 29000:
                    expected = sign * (9 if tactical > 0 else -9)
                assert rust.review_score(key, side, .25, tactical, 100) == expected, b.fen()


def test_rust_encoder_without_cython(monkeypatch):
    from core.chess_ai import _fast_encode
    from training.common.encoding import _encode_board_numpy, encode_board_array
    from search import mcts
    monkeypatch.setattr(mcts, 'HAS_CYTHON_BATCH', False)
    monkeypatch.setattr(mcts, 'cy_encode_board_batch', None)
    monkeypatch.setenv('CHESS_ENCODE_FORCE_PYTHON', '0')
    engine = MCTS(torch.nn.Identity(), torch.device('cpu'), {}, [], encode_board_array)
    engine.rust, engine.rust_board = rust, True
    assert engine._init_native_board(rust.Rollouts(), chess.Board())
    for board in positions():
        expected = _encode_board_numpy(board)
        np.testing.assert_array_equal(_fast_encode(board), expected)
        np.testing.assert_array_equal(engine._encode_native([engine._position_key(board)])[0], expected)


@pytest.mark.skipif(not hasattr(rust, 'move_guard'), reason='Rebuild Rust guards')
def test_move_guards_against_real_history(monkeypatch):
    boards = list(positions())
    cycle = chess.Board()
    for uci in 'g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1'.split():
        cycle.push_uci(uci)
        boards.append(cycle.copy())
    for half in (97, 98, 99):
        boards.append(chess.Board(f'7k/5K2/8/6Q1/8/8/8/8 w - - {half} 77'))
    monkeypatch.setattr(tactical_kernels, 'backend', None)
    for index, board in enumerate(boards):
        guard = rust.move_guard(tactical_kernels.reversible_keys(board), board.halfmove_clock)
        assert guard is not None, board.fen()
        side = board.turn
        lead = repetition.material(board, side)
        key = tactical_kernels.key(board)
        assert rust.safe_replies(key, not side, 1) == repetition.safe_replies(board, not side, 1, None)
        assert rust.exposed_queen(key) == any(
            tactical_kernels.see(board, m) >= 300
            for m in board.generate_legal_captures(to_mask=board.queens & board.occupied_co[not side]))
        moves = list(board.legal_moves)
        sample = moves if index >= len(boards) - 10 else moves[:2]
        for move in sample:
            raw = (move.from_square, move.to_square, move.promotion)
            board.push(move)
            try:
                count = 3 if board.is_repetition(3) else 2 if board.is_repetition(2) else 1
                assert guard.repetition(raw) == count
                progress = board.is_checkmate() or (
                    not board.is_game_over() and count == 1
                    and not board.can_claim_threefold_repetition() and not board.can_claim_fifty_moves()
                    and repetition.safe_replies(board, side, lead, None))
                assert guard.progress(raw) == progress, board.fen()
                result = 'play'
                if board.is_checkmate():
                    result = 'win'
                elif board.is_game_over() or count == 3 or board.is_fifty_moves():
                    result = 'draw'
                else:
                    for reply in list(board.legal_moves):
                        board.push(reply)
                        mating = board.is_checkmate()
                        board.pop()
                        if mating:
                            result = 'loss'
                            break
                assert guard.outcome(raw) == result, board.fen()
            finally:
                board.pop()
