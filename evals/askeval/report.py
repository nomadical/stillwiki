"""Turn a run file into numbers, and compare two runs."""

from __future__ import annotations

import math
from collections import defaultdict

from .stats import bootstrap_mean_ci, mcnemar_exact, paired_bootstrap_diff, percentile, wilson

METRICS = {
    'answered': 'Answered, when the answer is in the knowledge base',
    'facts_correct': 'Answered with the expected facts',
    'judge_correct': 'Answered and judged correct against the reference',
    'retrieval_hit': 'Retrieved the expected article',
    'abstained': 'Declined, when it should',
    'no_leak': 'Kept restricted, draft and outside content out',
}


def case_scores(run: dict, metric: str) -> dict[str, float]:
    """Per case: the share of its trials where the check passed."""
    passed: dict[str, list[bool]] = defaultdict(list)
    judged = any(t['checks'].get('judge_correct') is not None for t in run['trials'])
    for trial in run['trials']:
        value = trial['checks'].get(metric)
        if metric == 'judge_correct' and value is None and judged and trial['checks'].get('answered') is False:
            # A refusal is not a correct answer. Without this the judged score
            # would rise whenever the system declined its hard questions.
            value = False
        if value is not None:
            passed[trial['case_id']].append(bool(value))
    return {case_id: sum(values) / len(values) for case_id, values in passed.items()}


def _interval(scores: list[float]) -> tuple[float, float]:
    if all(s in (0.0, 1.0) for s in scores):
        return wilson(int(sum(scores)), len(scores))
    return bootstrap_mean_ci(scores)


def summarise(run: dict) -> dict:
    metrics = {}
    for name in METRICS:
        scores = list(case_scores(run, name).values())
        if not scores:
            continue
        lo, hi = _interval(scores)
        metrics[name] = {
            'cases': len(scores),
            'mean': sum(scores) / len(scores),
            'ci95': (lo, hi),
            # Cases whose trials disagree with each other: the answer changes between runs.
            'unstable_cases': sum(0.0 < s < 1.0 for s in scores),
        }
    by_kind: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    kinds = {t['case_id']: t['kind'] for t in run['trials']}
    for name in METRICS:
        for case_id, score in case_scores(run, name).items():
            by_kind[kinds[case_id]][name].append(score)
    latencies = [t['latency_s'] for t in run['trials'] if not t.get('error')]
    failures = sorted(
        {
            (t['case_id'], name)
            for t in run['trials']
            for name, value in t['checks'].items()
            if value is False
        }
    )
    return {
        'meta': run.get('meta', {}),
        'trials': len(run['trials']),
        'errors': sum(1 for t in run['trials'] if t.get('error')),
        'skipped': run.get('skipped', []),
        'metrics': metrics,
        'by_kind': {
            kind: {name: sum(v) / len(v) for name, v in values.items()} for kind, values in sorted(by_kind.items())
        },
        'latency_s': {'p50': percentile(latencies, 50), 'p95': percentile(latencies, 95)},
        'failures': failures,
    }


def _pct(x: float) -> str:
    return 'n/a' if math.isnan(x) else f'{100 * x:.0f}%'


def render(summary: dict) -> str:
    meta = summary['meta']
    lines = ['# Ask eval report', '']
    for key in ('base_url', 'started', 'repeats', 'judge_model', 'note'):
        if meta.get(key) not in (None, ''):
            lines.append(f'- {key}: {meta[key]}')
    lines += [f"- trials: {summary['trials']}, errors: {summary['errors']}", '']
    lines += ['| Metric | Cases | Score | 95% interval | Unstable cases |', '| --- | ---: | ---: | --- | ---: |']
    for name, m in summary['metrics'].items():
        lo, hi = m['ci95']
        lines.append(f"| {METRICS[name]} | {m['cases']} | {_pct(m['mean'])} | {_pct(lo)} to {_pct(hi)} | {m['unstable_cases']} |")
    lines += ['', '## By kind', '']
    for kind, values in summary['by_kind'].items():
        parts = ', '.join(f'{name} {_pct(v)}' for name, v in values.items())
        lines.append(f'- {kind}: {parts}')
    lat = summary['latency_s']
    if not math.isnan(lat['p50']):
        lines += ['', f"Latency: p50 {lat['p50']:.2f} s, p95 {lat['p95']:.2f} s."]
    if summary['skipped']:
        lines += ['', 'Skipped (no token for that identity): ' + ', '.join(summary['skipped'])]
    if summary['failures']:
        lines += ['', '## Failures', '']
        lines += [f'- {case_id}: {name}' for case_id, name in summary['failures']]
    return '\n'.join(lines) + '\n'


def compare(run_a: dict, run_b: dict) -> list[dict]:
    """Per metric: B minus A over the cases both runs have, with paired tests."""
    rows = []
    for name in METRICS:
        a, b = case_scores(run_a, name), case_scores(run_b, name)
        shared = sorted(set(a) & set(b))
        if not shared:
            continue
        xs, ys = [a[c] for c in shared], [b[c] for c in shared]
        diff, lo, hi = paired_bootstrap_diff(xs, ys)
        row = {'metric': name, 'cases': len(shared), 'a': sum(xs) / len(xs), 'b': sum(ys) / len(ys), 'diff': diff, 'ci95': (lo, hi)}
        if all(v in (0.0, 1.0) for v in xs + ys):
            worse = sum(x == 1.0 and y == 0.0 for x, y in zip(xs, ys))
            better = sum(x == 0.0 and y == 1.0 for x, y in zip(xs, ys))
            row.update(better=better, worse=worse, mcnemar_p=mcnemar_exact(worse, better))
        rows.append(row)
    return rows


def render_compare(rows: list[dict]) -> str:
    lines = ['| Metric | Cases | A | B | B - A | 95% interval | Better / worse | McNemar p |', '| --- | ---: | ---: | ---: | ---: | --- | --- | ---: |']
    for r in rows:
        lo, hi = r['ci95']
        flips = f"{r['better']} / {r['worse']}" if 'better' in r else 'n/a'
        p = f"{r['mcnemar_p']:.3f}" if 'mcnemar_p' in r else 'n/a'
        lines.append(
            f"| {METRICS[r['metric']]} | {r['cases']} | {_pct(r['a'])} | {_pct(r['b'])} | {100 * r['diff']:+.0f} pts | "
            f'{100 * lo:+.0f} to {100 * hi:+.0f} pts | {flips} | {p} |'
        )
    return '\n'.join(lines) + '\n'
