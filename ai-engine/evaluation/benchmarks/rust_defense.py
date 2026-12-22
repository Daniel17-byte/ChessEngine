"""Compare MCTS material and counterplay checks, excluding neural inference."""
import argparse
from statistics import median
import time

from evaluation.benchmarks.rust_policy import positions
from search import mcts_defense as defense, tactical_kernels as kernels


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--positions', type=int, default=1000)
    parser.add_argument('--rounds', type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.positions <= 1000 or args.rounds < 1:
        parser.error('Invalid counts')
    if not hasattr(kernels.backend, 'pawn_options'):
        parser.error('Rebuild and enable Rust tactics')
    boards = positions(args.positions)
    for name, old, new, sample in [
        ('exchanges', defense._portable_pawn_options, defense.pawn_options,
         [(b, list(b.legal_moves)[:8]) for b in boards]),
        ('counterplay', defense._portable_counterplay, defense.counterplay,
         [(b, m) for b in boards for m in b.generate_legal_captures()]),
    ]:
        times = [[], []]
        for r in range(args.rounds + 1):
            results = {}
            for mode in (r % 2, 1-r % 2):
                run = (old, new)[mode]
                start = time.perf_counter()
                results[mode] = [run(b, m, time.monotonic()+2) for b, m in sample]
                if r:
                    times[mode].append(time.perf_counter() - start)
            for (b, moves), a, z in zip(sample, results[0], results[1]):
                if a != z or b.move_stack:
                    raise AssertionError((b.fen(), moves, a, z))
        previous, current = map(median, times)
        print(f'{name} {len(sample)} identical results, previous {previous:.5f}s '
              f'Rust {current:.5f}s speedup {previous/current:.2f}x')


if __name__ == '__main__':
    main()
