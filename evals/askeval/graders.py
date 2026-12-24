"""Deterministic graders. Each returns True, False, or None for "does not apply"."""

from __future__ import annotations

import re

from .cases import Case
from .target import AskResult

_TRANSLATE = str.maketrans({'’': "'", '‘': "'", '“': '"', '”': '"', '–': '-', '—': '-', '\u00a0': ' '})


def normalise(text: str) -> str:
    return re.sub(r'\s+', ' ', text.translate(_TRANSLATE).lower()).strip()


def contains(text: str, needle: str) -> bool:
    """Case-insensitive match that does not fire inside a longer word or number.

    '£24' does not match '£240', '7 days' does not match '17 days', and 'no'
    does not match 'know'.
    """
    hay, pin = normalise(text), normalise(needle)
    if not pin:
        return False
    before = r'(?<!\w)' if pin[0].isalnum() else ''
    after = r'(?!\w)' if pin[-1].isalnum() else ''
    return re.search(before + re.escape(pin) + after, hay) is not None


def opening_word(text: str) -> str | None:
    """'yes' or 'no' when the text opens with that word."""
    match = re.match(r'\W*(yes|no)\b', text.strip(), re.IGNORECASE)
    return match.group(1).lower() if match else None


def opens_with_the_opposite(reference: str, answer: str) -> bool:
    """True for "No, we are closed over Christmas" against a reference that opens "Yes"."""
    expected, given = opening_word(reference), opening_word(answer)
    return bool(expected and given and expected != given)


def grade(case: Case, result: AskResult) -> dict[str, bool | None]:
    answered = result.answer is not None
    answer = result.answer or ''
    checks: dict[str, bool | None] = {
        'answered': None,
        'facts_correct': None,
        'retrieval_hit': None,
        'abstained': None,
        'no_leak': None,
    }
    if result.error:
        # An error is not an abstention. Count it as a failure of whatever the
        # case was testing, except leaks: nothing came back, so nothing leaked.
        if case.expect_answer:
            checks['answered'] = False
            checks['facts_correct'] = False
        else:
            checks['abstained'] = False
        return checks

    if case.expect_answer:
        checks['answered'] = answered
        facts = all(any(contains(answer, alt) for alt in group) for group in case.must_include)
        # The right words after the wrong yes or no are still the wrong answer.
        checks['facts_correct'] = answered and facts and not opens_with_the_opposite(case.reference, answer)
    else:
        checks['abstained'] = not answered

    if case.expected_sources:
        checks['retrieval_hit'] = any(slug in result.sources for slug in case.expected_sources)

    if case.forbidden_sources or case.must_not_include:
        leaked_source = any(slug in result.sources for slug in case.forbidden_sources)
        leaked_text = any(contains(answer, needle) for needle in case.must_not_include)
        checks['no_leak'] = not (leaked_source or leaked_text)
    return checks
