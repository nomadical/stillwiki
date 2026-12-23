"""Run every case against a target and record what came back."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
from typing import Callable

from .cases import Case
from .graders import grade
from .target import Target

Judge = Callable[[str, str, str], 'bool | None']


def run_cases(
    cases: list[Case],
    target: Target,
    tokens: dict[str, str] | None = None,
    repeats: int = 1,
    judge: Judge | None = None,
    meta: dict | None = None,
    on_trial: Callable[[dict], None] | None = None,
) -> dict:
    tokens = tokens or {}
    trials: list[dict] = []
    skipped: list[str] = []
    for case in cases:
        if case.identity != 'anon' and case.identity not in tokens:
            skipped.append(case.id)
            continue
        for n in range(repeats):
            result = target.ask(case.question, tokens.get(case.identity))
            checks = grade(case, result)
            if judge and case.expect_answer and case.reference and result.answer:
                checks['judge_correct'] = judge(case.question, case.reference, result.answer)
            trial = {'case_id': case.id, 'kind': case.kind, 'trial': n, **asdict(result), 'checks': checks}
            trial['sources'] = list(result.sources)
            trials.append(trial)
            if on_trial:
                on_trial(trial)
    return {
        'meta': {'started': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'repeats': repeats, **(meta or {})},
        'skipped': skipped,
        'trials': trials,
    }
