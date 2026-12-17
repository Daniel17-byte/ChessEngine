"""Summarize complete or partial paired runs: python -m evaluation.benchmarks.suite_report FILE."""
from collections import Counter
import json
from pathlib import Path
import random
from statistics import mean
import sys


def summary(records):
    pairs = [r for r in records if all(r[k]['loss_cp'] is not None for k in ('off','on'))]
    puzzles = [r for r in records if r['solution']]
    out = dict(count=len(records), cp_pairs=len(pairs), puzzles=len(puzzles),
               changed=sum(r['on']['move'] != r['off']['move'] for r in records))
    for k in ('off','on'):
        stats = Counter()
        for r in records:
            stats.update(r[k]['stats'])
        out[k] = dict(
            mean_cp=round(mean(r[k]['loss_cp'] for r in pairs), 2) if pairs else None,
            blunders_200cp=sum(r[k]['loss_cp'] >= 200 for r in pairs),
            matches=sum(r[k]['match'] for r in records),
            puzzle_first_move=sum(r[k]['move'] == r['solution'] for r in puzzles),
            missed_winning_mate=sum(r['reference'].startswith('#+') and
                                    not r[k]['score'].startswith('#+') for r in records),
            allowed_mate=sum(not r['reference'].startswith('#-') and
                             r[k]['score'].startswith('#-') for r in records),
            mean_ms=round(mean(r[k]['ms'] for r in records), 2),
            mean_depth=round(mean(r[k]['depth'] for r in records), 2), stats=stats)
    if pairs:
        delta = [r['on']['loss_cp'] - r['off']['loss_cp'] for r in pairs]
        rng = random.Random(42)
        samples = sorted(sum(rng.choices(delta, k=len(delta))) / len(delta) for _ in range(2000))
        out['delta_cp'] = round(mean(delta), 2)
        out['paired_bootstrap_95_cp'] = [round(samples[i], 2) for i in (50,1949)]
    return out


def report(path):
    header, *records = map(json.loads, path.read_text().splitlines())
    if not records:
        raise ValueError('No completed positions')
    for key in ('model','device','judge'):
        values = {r[key] for r in records}
        if len(values) != 1:
            raise ValueError(f'Mixed {key} in run')
        header[key] = values.pop()
    by_group = {g: summary([r for r in records if r['category'] == g])
                for g in sorted({r['category'] for r in records})}
    result = dict(**header, total=summary(records), categories=by_group)
    losses = []
    for r in records:
        before, after = r['off'], r['on']
        if before['loss_cp'] is None or after['loss_cp'] is None:
            continue
        delta = after['loss_cp'] - before['loss_cp']
        if delta > 0:
            losses.append(dict(delta_cp=delta, fen=r['fen'], category=r['category'],
                               off=before['move'], on=after['move'], best=r['best']))
    result['regressions'] = sorted(losses, key=lambda x: -x['delta_cp'])[:10]
    for name, row in [('total', result['total']), *by_group.items()]:
        print(name, row['count'], 'CP', row['off']['mean_cp'], '->', row['on']['mean_cp'],
              'ms', row['off']['mean_ms'], '->', row['on']['mean_ms'])
    path.with_suffix('.summary.json').write_text(json.dumps(result, indent=2) + '\n')
    return result


if __name__ == '__main__':
    report(Path(sys.argv[1]))
