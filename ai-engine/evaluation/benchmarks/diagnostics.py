"""Metrics shared by position reports and paired comparisons."""
import random
from statistics import mean, median


def telemetry(bot):
    review = bot.mcts.last_review or {}
    tree = getattr(bot.mcts, 'last_exploration', {})
    replies = list(tree.get('replies', {}).values())
    return dict(rootSeen=tree.get('visited', 0), rootTotal=tree.get('legal', 0),
                repliesSeen=sum(r['visited'] for r in replies),
                repliesTotal=sum(r['legal'] for r in replies),
                reviewDepth=review.get('depth', 0), widths=review.get('widths', []),
                replyWidths=review.get('reply_widths', {}),
                threats=review.get('confirmed_replies', {}),
                decision=review.get('reason', 'direct'), initial=review.get('initial'),
                tableHits=bot.mcts.last_table_hits, locked=bot.mcts.last_locked)


def metrics(rows):
    losses = [r['loss'] for r in rows]
    result = dict(medianLoss=median(losses), nearBest=sum(x <= 25 for x in losses),
                  severe=sum(x >= 500 for x in losses),
                  allowedMate=sum(r.get('allowedMate', False) for r in rows),
                  lostWins=sum(r.get('lostWin', False) for r in rows),
                  missedCaptures=sum(r.get('missedCapture', False) for r in rows))
    if rows[0].get('ponderMs') is not None:
        result.update(topOne=sum(r['predicted'] for r in rows),
                      prepared=sum(r['prepared'] for r in rows), instant=sum(r['instant'] for r in rows),
                      resumed=sum(r.get('treeVisits', 0) > 0 for r in rows),
                      treeVisits=sum(r.get('treeVisits', 0) for r in rows),
                      reused=sum(r['reused'] for r in rows), ponderMs=round(mean(r['ponderMs'] for r in rows)))
    if not any('rootTotal' in r for r in rows):
        return result
    for name in ('root', 'replies'):
        total = sum(r.get(name+'Total', 0) for r in rows)
        result[name+'Samples'] = total
        if total:
            result[name+'Coverage'] = round(100*sum(r.get(name+'Seen', 0) for r in rows)/total, 1)
    searched = [r for r in rows if r.get('simulations')]
    reviewed = [r for r in rows if r.get('reviewDepth')]
    changed = [r for r in rows if r.get('initial') and r['initial'] != r['move']]
    result.update(reviewed=len(reviewed), overrides=len(changed),
                  overrideBest=sum(r['move'] == r['best'] for r in changed),
                  overrideLost=sum(r['initial'] == r['best'] for r in changed),
                  threatCases=sum(bool(r.get('threats')) for r in rows),
                  tableCases=sum(bool(r.get('tableHits')) for r in rows),
                  earlyStops=sum(bool(r.get('locked')) for r in rows))
    if reviewed:
        result['reviewDepth'] = round(mean(r['reviewDepth'] for r in reviewed), 2)
    if searched:
        result['simsPerSecond'] = round(1000*sum(r['simulations'] for r in searched)
                                         / max(.01, sum(r['ms'] for r in searched)))
    return result


def compare(before, after):
    """Negative paired delta favors the new engine. Require identical positions."""
    if not before or len(before) != len(after) or any(
            (a['fen'], a['category'], a['budget']) != (b['fen'], b['category'], b['budget'])
            for a, b in zip(before, after)):
        raise ValueError('Mismatched position sets')
    delta = [b['loss'] - a['loss'] for a, b in zip(before, after)]
    rng = random.Random(42)
    samples = sorted(sum(rng.choices(delta, k=len(delta))) / len(delta) for _ in range(2000))
    return dict(pairs=len(delta), improved=sum(d < 0 for d in delta),
                regressed=sum(d > 0 for d in delta), unchanged=delta.count(0),
                deltaCp=round(mean(delta), 2), interval=[round(samples[i], 2) for i in (50, 1949)],
                verdict='improved' if samples[1949] < 0 else
                        'regressed' if samples[50] > 0 else 'inconclusive')


def previous_comparison(directory, config, meta, rows):
    from runtime.training_runs import RunStore
    import json
    store = RunStore(directory.parent)
    for record in store.history(limit=None):
        old = record.get('metrics', {})
        if (record.get('status') != 'completed' or record.get('config') != config
                or old.get('suiteHash') != meta['suiteHash'] or old.get('judgeName') != meta['judgeName']):
            continue
        try:
            path = store.root / store.read(record['id'])['id'] / 'report.json'
            prior = json.loads(path.read_text())
            return dict(previous=record['id'], **compare(prior['cases'], rows))
        except (ValueError, KeyError, OSError):
            continue
