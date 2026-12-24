"""Command line: python -m askeval <command>."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .cases import CASES_PATH, corpus_drop_sql, corpus_sql, load_cases, load_corpus
from .judge import JudgeConfig, case_judge, check_judge
from .report import compare, render, render_compare, summarise
from .runner import run_cases
from .graders import grade
from .target import AskResult, HttpTarget


def _tokens() -> dict[str, str]:
    """Identity tokens from the environment: ASKEVAL_TOKEN_STAFF=<jwt> gives identity 'staff'."""
    prefix = 'ASKEVAL_TOKEN_'
    return {key[len(prefix):].lower(): value for key, value in os.environ.items() if key.startswith(prefix) and value}


def cmd_corpus_sql(args: argparse.Namespace) -> None:
    sys.stdout.write(corpus_drop_sql() if args.drop else corpus_sql(load_corpus()))


def cmd_run(args: argparse.Namespace) -> None:
    cases = load_cases(Path(args.cases))
    if args.only:
        cases = [c for c in cases if c.kind in args.only or c.id in args.only]
    config = JudgeConfig.from_env() if args.judge else None
    judge_fn = case_judge(config) if config else None

    def progress(trial: dict) -> None:
        failed = [name for name, value in trial['checks'].items() if value is False]
        print(f"{trial['case_id']:>5} {'FAIL ' + ','.join(failed) if failed else 'ok'}", file=sys.stderr)

    run = run_cases(
        cases,
        HttpTarget(args.base_url, lang=args.lang, timeout_s=args.timeout),
        tokens=_tokens(),
        repeats=args.repeats,
        judge=judge_fn,
        meta={'base_url': args.base_url, 'judge_model': config.model if config else None, 'note': args.note},
        on_trial=progress,
    )
    Path(args.out).write_text(json.dumps(run, indent=1, ensure_ascii=False) + '\n', encoding='utf-8')
    sys.stdout.write(render(summarise(run)))


def cmd_regrade(args: argparse.Namespace) -> None:
    """Grade a saved run again with the current cases, without asking the server anything."""
    cases = {c.id: c for c in load_cases(Path(args.cases))}
    run = json.loads(Path(args.run).read_text(encoding='utf-8'))
    config = JudgeConfig.from_env() if args.judge else None
    judge_fn = case_judge(config) if config else None
    verdicts: dict[tuple[str, str], bool | None] = {}
    for trial in run['trials']:
        case = cases[trial['case_id']]
        result = AskResult(trial['answer'], tuple(trial['sources']), trial['latency_s'], trial.get('error'))
        checks = grade(case, result)
        if config and case.expect_answer and case.reference and result.answer:
            key = (case.id, result.answer)
            if key not in verdicts:
                verdicts[key] = judge_fn(case, result.answer)
            checks['judge_correct'] = verdicts[key]
        elif 'judge_correct' in trial['checks'] and case.expect_answer and result.answer:
            # Without --judge the stored verdict stays: the answer it was given for has not changed.
            checks['judge_correct'] = trial['checks']['judge_correct']
        trial['checks'] = checks
    if config:
        run['meta']['judge_model'] = config.model
    Path(args.out or args.run).write_text(json.dumps(run, indent=1, ensure_ascii=False) + '\n', encoding='utf-8')
    sys.stdout.write(render(summarise(run)))


def cmd_report(args: argparse.Namespace) -> None:
    sys.stdout.write(render(summarise(json.loads(Path(args.run).read_text(encoding='utf-8')))))


def cmd_compare(args: argparse.Namespace) -> None:
    a = json.loads(Path(args.a).read_text(encoding='utf-8'))
    b = json.loads(Path(args.b).read_text(encoding='utf-8'))
    sys.stdout.write(render_compare(compare(a, b)))


def cmd_judge_check(args: argparse.Namespace) -> None:
    print(json.dumps(check_judge(JudgeConfig.from_env()), indent=1, ensure_ascii=False))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog='askeval', description="Evals for stillwiki's Ask the KB endpoint.")
    sub = parser.add_subparsers(dest='command', required=True)

    p = sub.add_parser('corpus-sql', help='print SQL that loads the fixture corpus')
    p.add_argument('--drop', action='store_true', help='print SQL that removes it instead')
    p.set_defaults(func=cmd_corpus_sql)

    p = sub.add_parser('run', help='run the cases against a stillwiki server')
    p.add_argument('--base-url', default='http://localhost:8787')
    p.add_argument('--cases', default=str(CASES_PATH))
    p.add_argument('--out', default='run.json')
    p.add_argument('--repeats', type=int, default=1, help='ask each question this many times')
    p.add_argument('--lang', default='en')
    p.add_argument('--timeout', type=float, default=120.0)
    p.add_argument('--judge', action='store_true', help='also grade answers with the LLM judge (JUDGE_URL, JUDGE_MODEL)')
    p.add_argument('--only', nargs='*', help='case ids or kinds to run')
    p.add_argument('--note', default='', help='free text stored with the run, e.g. the model and prompt version')
    p.set_defaults(func=cmd_run)

    p = sub.add_parser('regrade', help='grade a saved run again with the current cases')
    p.add_argument('run')
    p.add_argument('--cases', default=str(CASES_PATH))
    p.add_argument('--out', help='write here instead of over the run file')
    p.add_argument('--judge', action='store_true', help='also grade answers with the LLM judge')
    p.set_defaults(func=cmd_regrade)

    p = sub.add_parser('report', help='print the report for a saved run')
    p.add_argument('run')
    p.set_defaults(func=cmd_report)

    p = sub.add_parser('compare', help='compare two saved runs, B against A')
    p.add_argument('a')
    p.add_argument('b')
    p.set_defaults(func=cmd_compare)

    p = sub.add_parser('judge-check', help='score the LLM judge against the hand-labelled answers')
    p.set_defaults(func=cmd_judge_check)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == '__main__':
    main()
