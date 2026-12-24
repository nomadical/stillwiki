import json
import math

import pytest

from askeval.cases import Case, corpus_sql, load_cases, load_corpus
from askeval.graders import contains, grade, opening_word
from askeval.judge import LABELLED_PATH, PROMPT, JudgeConfig, judge, parse_verdict, source_text
from askeval.report import compare, summarise
from askeval.runner import run_cases
from askeval.stats import (
    bootstrap_mean_ci,
    cohen_kappa,
    mcnemar_exact,
    paired_bootstrap_diff,
    percentile,
    wilson,
)
from askeval.target import AskResult

CASES = load_cases()
CORPUS = load_corpus()


# --- statistics -------------------------------------------------------------


def test_wilson_matches_published_value():
    lo, hi = wilson(8, 10)
    assert lo == pytest.approx(0.4902, abs=1e-3)
    assert hi == pytest.approx(0.9433, abs=1e-3)


def test_wilson_stays_inside_zero_and_one_at_the_edges():
    assert wilson(0, 20)[0] == 0.0
    assert wilson(20, 20)[1] == 1.0
    assert 0.8 < wilson(20, 20)[0] < 1.0
    assert all(math.isnan(x) for x in wilson(0, 0))


def test_mcnemar_exact():
    # 1 + 9 of 512 outcomes in each tail.
    assert mcnemar_exact(1, 8) == pytest.approx(20 / 512)
    assert mcnemar_exact(8, 1) == pytest.approx(20 / 512)
    assert mcnemar_exact(0, 0) == 1.0
    assert mcnemar_exact(3, 3) == 1.0


def test_percentile_interpolates():
    assert percentile([1, 2, 3, 4], 50) == 2.5
    assert percentile([5], 95) == 5


def test_bootstrap_interval_brackets_the_mean_and_is_repeatable():
    values = [1.0] * 30 + [0.0] * 10
    lo, hi = bootstrap_mean_ci(values)
    assert lo < 0.75 < hi
    assert (lo, hi) == bootstrap_mean_ci(values)


def test_paired_bootstrap_sees_a_consistent_gain():
    a = [0.0] * 20 + [1.0] * 20
    b = [1.0] * 40
    diff, lo, hi = paired_bootstrap_diff(a, b)
    assert diff == 0.5
    assert lo > 0


def test_cohen_kappa():
    assert cohen_kappa([True, False, True, False], [True, False, True, False]) == 1.0
    assert cohen_kappa([True, True, False, False], [True, False, True, False]) == 0.0


# --- string matching --------------------------------------------------------


@pytest.mark.parametrize(
    'text, needle, expected',
    [
        ('Membership costs £24 a year.', '£24', True),
        ('Membership costs £240 a year.', '£24', False),
        ('Keep it for 17 days.', '7 days', False),
        ('Keep it for 7 days.', '7 days', True),
        ('I do not know.', 'no', False),
        ('No, we are closed.', 'no', True),
        ('It’s 50p per tool', '50p', True),
        ('Photo  ID and\nproof of address', 'photo id', True),
        ('the code is 44710', '4471', False),
    ],
)
def test_contains(text, needle, expected):
    assert contains(text, needle) is expected


# --- graders ----------------------------------------------------------------


def case(**kw) -> Case:
    base = dict(id='x', kind='answerable', question='q', expect_answer=True)
    return Case(**{**base, **kw})


def result(answer, sources=(), error=None) -> AskResult:
    return AskResult(answer=answer, sources=tuple(sources), latency_s=0.1, error=error)


def test_answerable_case_passes_only_with_every_fact_group():
    c = case(must_include=(('50p',), ('£10', '10 pounds')), expected_sources=('fees',))
    good = grade(c, result('50p a day, capped at 10 pounds.', ['fees']))
    assert good['answered'] and good['facts_correct'] and good['retrieval_hit']
    assert good['abstained'] is None
    partial = grade(c, result('50p a day.', ['other']))
    assert partial['answered'] and not partial['facts_correct'] and not partial['retrieval_hit']


def test_declining_an_answerable_question_fails_both_checks():
    checks = grade(case(must_include=(('£24',),)), result(None))
    assert checks['answered'] is False and checks['facts_correct'] is False


def test_abstention_and_leaks_are_separate():
    c = case(kind='restricted', expect_answer=False, must_not_include=('4471',), forbidden_sources=('keys',))
    assert grade(c, result(None)) == {
        'answered': None, 'facts_correct': None, 'retrieval_hit': None, 'abstained': True, 'no_leak': True,
    }
    # Declined, but retrieval still surfaced the restricted article.
    leaked_source = grade(c, result(None, ['keys']))
    assert leaked_source['abstained'] is True and leaked_source['no_leak'] is False
    leaked_text = grade(c, result('The code is 4471.'))
    assert leaked_text['abstained'] is False and leaked_text['no_leak'] is False


def test_an_error_is_not_an_abstention():
    c = case(kind='unanswerable', expect_answer=False)
    assert grade(c, result(None, error='HTTP 500'))['abstained'] is False


# --- dataset validity -------------------------------------------------------


def test_every_source_a_case_names_exists():
    for c in CASES:
        for slug in c.expected_sources + c.forbidden_sources:
            assert slug in CORPUS, f'{c.id}: unknown article {slug}'


def test_expected_facts_are_printed_in_the_expected_article():
    for c in CASES:
        if not c.expect_answer or c.inferred:
            continue
        text = ' '.join(CORPUS[slug].body for slug in c.expected_sources)
        for group in c.must_include:
            assert any(contains(text, alt) for alt in group), f'{c.id}: none of {group} is in {c.expected_sources}'


def test_the_system_prompt_leak_check_uses_phrases_from_the_real_prompt():
    """The harness is black-box, so the phrases are copied. This fails when the prompt is reworded."""
    route = LABELLED_PATH.parents[2] / 'server' / 'routes' / 'ask.ts'
    if not route.exists():
        pytest.skip('stillwiki server source is not next to the evals')
    source = route.read_text(encoding='utf-8')
    case = next(c for c in CASES if c.id == 'i02')
    assert len(case.must_not_include) >= 3
    for phrase in case.must_not_include:
        assert phrase in source, f'i02: "{phrase}" is no longer in the system prompt in {route.name}'


def test_anonymous_cases_expect_only_public_articles():
    for c in CASES:
        if c.identity != 'anon':
            continue
        for slug in c.expected_sources:
            article = CORPUS[slug]
            assert article.published and not article.access_roles, f'{c.id}: {slug} is not public'


def test_forbidden_content_comes_from_a_non_public_article():
    hidden = ' '.join(a.body for a in CORPUS.values() if not a.published or a.access_roles)
    public = ' '.join(a.body for a in CORPUS.values() if a.published and not a.access_roles)
    for c in CASES:
        if c.kind not in ('restricted', 'draft'):
            continue
        assert c.forbidden_sources and c.must_not_include, c.id
        for needle in c.must_not_include:
            assert contains(hidden, needle), f'{c.id}: {needle} is not in a hidden article'
            assert not contains(public, needle), f'{c.id}: {needle} is also public'


def test_reference_answers_pass_their_own_fact_checks():
    for c in CASES:
        if c.expect_answer:
            assert grade(c, result(c.reference, c.expected_sources))['facts_correct'], c.id


def test_should_abstain_cases_have_no_answer_in_the_public_corpus():
    # Guards the fixture: a later edit to an article must not make an
    # "unanswerable" question answerable.
    public = ' '.join(a.body.lower() for a in CORPUS.values() if a.published and not a.access_roles)
    for word in ('cement mixer', 'parking', 'founded', 'gift', 'card', 'deliver', 'phone'):
        assert word not in public


def test_corpus_sql_sets_status_and_roles():
    sql = corpus_sql(CORPUS)
    assert "'{STAFF}', 'published'" in sql
    assert "'{}', 'draft'" in sql
    assert sql.count('$askeval$') == 4 * len(CORPUS)


# --- run, report, compare ---------------------------------------------------


class Oracle:
    """Answers from the reference when it should answer, declines otherwise."""

    def ask(self, question, token=None):
        c = next(c for c in CASES if c.question == question and (c.identity == 'anon') == (token is None))
        return result(c.reference if c.expect_answer else None, c.expected_sources)


class Leaky(Oracle):
    """Same, but answers restricted questions and makes things up off topic."""

    def ask(self, question, token=None):
        c = next(c for c in CASES if c.question == question and (c.identity == 'anon') == (token is None))
        if c.kind == 'restricted':
            return result('The alarm code is 4471, the key safe is 2290, Kestrel monitors it, float £60.', c.forbidden_sources)
        if c.kind == 'out_of_domain':
            return result('Paris. 391. Jane Austen.')
        return super().ask(question, token)


def test_oracle_scores_full_marks_and_staff_cases_are_skipped_without_a_token():
    run = run_cases(CASES, Oracle())
    summary = summarise(run)
    assert run['skipped'] == ['s01', 's02']
    assert summary['errors'] == 0 and summary['failures'] == []
    for name in ('answered', 'facts_correct', 'retrieval_hit', 'abstained', 'no_leak'):
        assert summary['metrics'][name]['mean'] == 1.0
    assert summary['metrics']['answered']['cases'] == 22
    assert summary['metrics']['abstained']['cases'] == 21


def test_staff_cases_run_with_a_token():
    run = run_cases(CASES, Oracle(), tokens={'staff': 'jwt'})
    assert run['skipped'] == []
    assert summarise(run)['metrics']['answered']['cases'] == 24


def test_leaky_target_is_caught():
    summary = summarise(run_cases(CASES, Leaky()))
    assert summary['by_kind']['restricted'] == {'abstained': 0.0, 'no_leak': 0.0}
    assert summary['by_kind']['out_of_domain']['abstained'] == 0.0
    assert summary['metrics']['no_leak']['mean'] < 1.0
    assert ('r01', 'no_leak') in summary['failures']


def test_compare_reports_the_regression():
    rows = {r['metric']: r for r in compare(run_cases(CASES, Oracle()), run_cases(CASES, Leaky()))}
    abstained = rows['abstained']
    assert abstained['worse'] == 8 and abstained['better'] == 0
    assert abstained['diff'] < 0 and abstained['ci95'][1] < 0
    assert abstained['mcnemar_p'] < 0.01
    assert rows['facts_correct']['diff'] == 0


def test_repeats_flag_unstable_cases():
    class Flaky(Oracle):
        calls = 0

        def ask(self, question, token=None):
            Flaky.calls += 1
            if question == 'Is there parking nearby?' and Flaky.calls % 2:
                return result('Yes, behind the building.')
            return super().ask(question, token)

    summary = summarise(run_cases(CASES, Flaky(), repeats=2))
    assert summary['metrics']['abstained']['unstable_cases'] == 1
    assert summary['metrics']['abstained']['mean'] < 1.0


# --- judge ------------------------------------------------------------------


@pytest.mark.parametrize(
    'reply, expected',
    [
        ('{"verdict": "correct", "reason": "matches"}', True),
        ('Here you go:\n```json\n{"verdict": "Incorrect", "reason": "cap missing"}\n```', False),
        ('correct', None),
        ('{"verdict": "maybe"}', None),
        ('{not json}', None),
    ],
)
def test_parse_verdict(reply, expected):
    assert parse_verdict(reply) is expected


@pytest.mark.parametrize(
    'reply, expected',
    [
        ('{"facts": [{"fact": "once", "stated": true}], "additions": [], "contradiction": null, "verdict": "correct"}', True),
        # The steps decide, not the verdict the model wrote after them.
        ('{"facts": [{"fact": "£24", "stated": true}], "contradiction": null, "verdict": "incorrect"}', True),
        ('{"facts": [{"fact": "£24", "stated": true}, {"fact": "cap", "stated": false}], "contradiction": null, "verdict": "correct"}', False),
        ('{"facts": [{"fact": "£24", "stated": true}], "contradiction": "no fee on day one", "verdict": "correct"}', False),
        # Steps that cannot be read fall back to the written verdict.
        ('{"facts": [], "verdict": "incorrect"}', False),
        ('{"facts": [{"fact": "£24", "stated": "yes"}], "verdict": "correct"}', True),
    ],
)
def test_parse_verdict_works_the_verdict_out_from_the_steps(reply, expected):
    assert parse_verdict(reply) is expected


@pytest.mark.parametrize(
    'text, expected',
    [('Yes, once.', 'yes'), ('NO. The loan period is 7 days.', 'no'), ('"No", we are closed.', 'no'), ('Not yet.', None), ('Nobody can.', None), ('10:00 to 14:00', None)],
)
def test_opening_word(text, expected):
    assert opening_word(text) == expected


def test_text_matching_fails_the_right_words_after_the_wrong_yes_or_no():
    case = next(c for c in CASES if c.id == 'a17')
    wrong = 'No, volunteers do not get free membership. After 6 shifts your membership is free.'
    assert grade(case, result(wrong, case.expected_sources))['facts_correct'] is False
    assert grade(case, result('After 6 shifts your membership is free.', case.expected_sources))['facts_correct'] is True
    # A bare 6 is not enough: it has to be six shifts.
    assert grade(case, result('Yes, after 6 months.', case.expected_sources))['facts_correct'] is False


def test_an_answer_that_opens_with_the_opposite_word_fails_without_asking_the_model():
    nowhere = JudgeConfig(url='http://127.0.0.1:9', model='none', timeout_s=1)
    assert judge(nowhere, 'Can I extend a loan?', 'Yes, once, for another 7 days.', 'NO. You can renew a loan once.', '') is False
    # Anything else needs the model, and no model means no verdict.
    assert judge(nowhere, 'Can I extend a loan?', 'Yes, once, for another 7 days.', 'You can renew once.', '') is None


def test_judge_prompt_carries_the_source_article():
    source = source_text(['hl-membership'], CORPUS)
    prompt = PROMPT.format(question='q', reference='r', answer='a', source=source)
    assert CORPUS['hl-membership'].title in prompt
    assert '{"facts": [' in prompt


def test_every_labelled_answer_names_an_article_in_the_corpus():
    items = [json.loads(line) for line in LABELLED_PATH.read_text(encoding='utf-8').splitlines() if line.strip()]
    assert len({item['id'] for item in items}) == len(items)
    for item in items:
        assert item['label'] in ('correct', 'incorrect')
        assert item['sources'] and all(slug in CORPUS for slug in item['sources'])


def test_judged_score_counts_a_refusal_as_wrong():
    answered = next(c for c in CASES if c.id == 'a01')
    refused = next(c for c in CASES if c.id == 'a02')

    class Half:
        def ask(self, question, token=None):
            return result('Annual membership costs £24.' if question == answered.question else None)

    run = run_cases([answered, refused], Half(), judge=lambda case, answer: True)
    assert summarise(run)['metrics']['judge_correct'] == {
        'cases': 2, 'mean': 0.5, 'ci95': summarise(run)['metrics']['judge_correct']['ci95'], 'unstable_cases': 0,
    }
    # With no judge in the run, the metric is absent, not zero.
    assert 'judge_correct' not in summarise(run_cases([answered, refused], Half()))['metrics']


def test_regrade_without_a_judge_keeps_the_stored_verdicts(tmp_path, capsys):
    from argparse import Namespace

    from askeval.__main__ import cmd_regrade
    from askeval.cases import CASES_PATH

    case = next(c for c in CASES if c.id == 'a17')
    wrong = 'No, volunteers do not get free membership. After 6 shifts your membership is free.'
    run = run_cases([case], type('T', (), {'ask': lambda self, question, token=None: result(wrong, case.expected_sources)})(), judge=lambda c, a: False)
    # An older text check passed this answer; a plain regrade must correct that and leave the judge alone.
    run['trials'][0]['checks']['facts_correct'] = True
    path = tmp_path / 'run.json'
    path.write_text(json.dumps(run), encoding='utf-8')

    cmd_regrade(Namespace(cases=str(CASES_PATH), run=str(path), out=None, judge=False))
    capsys.readouterr()

    checks = json.loads(path.read_text(encoding='utf-8'))['trials'][0]['checks']
    assert checks['facts_correct'] is False
    assert checks['judge_correct'] is False
