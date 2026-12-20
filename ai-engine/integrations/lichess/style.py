"""Descriptive opponent statistics, kept separate for each time category."""


def observe(board, our_color, forecasts):
    work = board.root()
    counts = dict(moves=0, captures=0, checks=0, predictions=0, top1=0, top5=0,
                  pondered=0, hits=0, replies=0, milliseconds=0)
    for i, move in enumerate(board.move_stack):
        if work.turn != our_color:
            counts['moves'] += 1
            counts['captures'] += int(work.is_capture(move))
            counts['checks'] += int(work.gives_check(move))
            item = forecasts.get(i)
            if item and item[0] == work.fen():
                _, policy, prepared, elapsed = item
                if policy:
                    counts['predictions'] += 1
                    counts['top1'] += int(move == policy[0])
                    counts['top5'] += int(move in policy[:5])
                if prepared:
                    counts['pondered'] += 1
                    counts['hits'] += int(move in prepared)
                if elapsed is not None:
                    counts['replies'] += 1
                    counts['milliseconds'] += elapsed
        work.push(move)
    return counts


def summarize(rows):
    totals = {}
    for row in rows:
        for key, value in row.items():
            totals[key] = totals.get(key, 0) + value
    def rate(key, base='moves'):
        return round(totals[key] / totals[base], 3) if totals.get(base) else None

    style = 'unknown'
    if totals.get('moves', 0) >= 20:
        style = 'tactical' if rate('checks') >= .12 or rate('captures') >= .35 else 'balanced'
    if totals.get('predictions', 0) >= 12 and rate('top5', 'predictions') < .60:
        style = 'unpredictable'
    return dict(games=len(rows), moves=totals.get('moves', 0), style=style,
                capture_rate=rate('captures'), check_rate=rate('checks'),
                policy_top1=rate('top1', 'predictions'), policy_top5=rate('top5', 'predictions'),
                predictions=totals.get('predictions', 0), pondered=totals.get('pondered', 0),
                ponder_hit_rate=rate('hits', 'pondered'), clock_samples=totals.get('replies', 0),
                average_ms=rate('milliseconds', 'replies'))


def weights(seconds, profile):
    if seconds < 1:
        return (1.,)
    if seconds < 3 or (profile.get('clock_samples', 0) >= 10 and profile['average_ms'] < 1200):
        return (.7, .3)
    if profile.get('style') == 'unpredictable':
        return (.35, .28, .22, .15)
    if profile.get('predictions', 0) >= 12 and profile['policy_top1'] >= .65:
        return (.65, .22, .13)
    return (.50, .25, .15, .10)
