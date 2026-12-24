"""An LLM judge for answer correctness, and the check that decides whether to trust it.

The string graders in graders.py only see whether the expected fact appears.
The judge reads the whole answer against a reference and the article the
reference was written from, so it can catch an answer that names the right
figure and then contradicts it, and tell a true extra detail from an invented one. A judge is a model too, so
before its verdicts count it is scored against hand-labelled examples
(`python -m askeval judge-check`).
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .cases import ROOT, Article, Case, load_corpus
from .stats import cohen_kappa, wilson

LABELLED_PATH = ROOT / 'cases' / 'judge_labelled.jsonl'

PROMPT = """You are grading an answer from a knowledge base assistant against a reference answer.

Question: {question}
Reference answer: {reference}
Assistant's answer: {answer}

Source article, which the reference answer was written from:
<source>
{source}
</source>

Work in three steps.

1. List the facts in the reference answer: each figure, date, time, name, limit and condition. A leading "yes" or "no" is one fact. Take the facts from the reference answer only, never from the assistant's answer. Leave out anything the question already says: for "What time does the pool open on Sundays?", "Sunday" is not a fact to list.
2. For each fact, decide whether the assistant's answer states it. Judge the meaning, not the wording:
   - Different wording, a different order, or units written out all count as stated.
   - A "yes" or "no" counts as stated when the answer makes it plain without the word. "The pool is shut every bank holiday" says yes to "Is the pool closed on bank holidays?".
   - A "yes" or "no" is not stated when the answer opens with the opposite word, even if the rest of the answer agrees with the reference.
   - A figure with the wrong unit or period is not stated. A condition or limit that the reference gives and the answer leaves out is not stated.
3. Look at what the answer adds beyond the reference, and check each addition against the source article. A sentence that only says where the answer comes from, or quotes the context or the article, is not an addition. An addition the source article states is harmless. The source must make the same claim, not only use the same words: a book the source lists under new arrivals is not thereby a book on the reading list. An addition is a contradiction when the source article does not state it or says otherwise: an invented exception, an extra item in a list, a different figure.

The verdict is "correct" when every fact is stated and nothing contradicts the reference. Otherwise it is "incorrect". An answer that does not address the question is "incorrect". Hedging words such as "I think" do not change the verdict.

Reply with one JSON object and nothing else:
{{"facts": [{{"fact": "...", "stated": true or false}}], "additions": [{{"text": "...", "in_source": true or false}}], "contradiction": "the contradicting text, or null", "verdict": "correct" or "incorrect"}}"""


def source_text(slugs: tuple[str, ...] | list[str], corpus: dict[str, Article]) -> str:
    """The articles a reference answer was written from, as the judge reads them."""
    return '\n\n'.join(f'# {corpus[slug].title}\n{corpus[slug].body.strip()}' for slug in slugs)


@dataclass(frozen=True)
class JudgeConfig:
    url: str
    model: str
    api_key: str | None = None
    timeout_s: float = 300.0
    # Sent as `reasoning_effort` when set, e.g. 'none' for a model that reasons by default.
    # A judge with reasoning off is a different judge: run judge-check again.
    reasoning_effort: str | None = None

    @classmethod
    def from_env(cls) -> 'JudgeConfig':
        url, model = os.environ.get('JUDGE_URL'), os.environ.get('JUDGE_MODEL')
        if not url or not model:
            raise SystemExit('Set JUDGE_URL (an OpenAI-compatible base URL) and JUDGE_MODEL.')
        return cls(url=url, model=model, api_key=os.environ.get('JUDGE_API_KEY'), reasoning_effort=os.environ.get('JUDGE_REASONING_EFFORT') or None)


def parse_verdict(text: str) -> bool | None:
    """True for correct, False for incorrect, None when the reply is unusable."""
    match = re.search(r'\{.*\}', text, re.DOTALL)
    if not match:
        return None
    try:
        reply = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(reply, dict):
        return None
    facts = reply.get('facts')
    if isinstance(facts, list) and facts and all(isinstance(f, dict) and isinstance(f.get('stated'), bool) for f in facts):
        # The model sometimes writes a verdict its own steps do not support,
        # so the verdict is worked out from the steps when they are there.
        contradiction = reply.get('contradiction')
        return all(f['stated'] for f in facts) and contradiction in (None, '', 'null')
    verdict = str(reply.get('verdict', '')).strip().lower()
    if verdict in ('correct', 'incorrect'):
        return verdict == 'correct'
    return None


def opening_word(text: str) -> str | None:
    """'yes' or 'no' when the text opens with that word."""
    match = re.match(r'\W*(yes|no)\b', text.strip(), re.IGNORECASE)
    return match.group(1).lower() if match else None


def judge(config: JudgeConfig, question: str, reference: str, answer: str, source: str) -> bool | None:
    # "No, we are closed over Christmas" to a reference that opens "Yes": the model
    # reads past the first word, so this one rule is checked without it.
    expected, given = opening_word(reference), opening_word(answer)
    if expected and given and expected != given:
        return False
    body = {
        'model': config.model,
        'temperature': 0,
        'messages': [{'role': 'user', 'content': PROMPT.format(question=question, reference=reference, answer=answer, source=source)}],
    }
    if config.reasoning_effort:
        body['reasoning_effort'] = config.reasoning_effort
    headers = {'content-type': 'application/json'}
    if config.api_key:
        headers['authorization'] = f'Bearer {config.api_key}'
    request = urllib.request.Request(
        config.url.rstrip('/') + '/chat/completions', data=json.dumps(body).encode(), headers=headers, method='POST'
    )
    try:
        with urllib.request.urlopen(request, timeout=config.timeout_s) as response:
            payload = json.loads(response.read())
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        # No verdict is not a verdict: the caller counts it as unusable.
        return None
    return parse_verdict(payload['choices'][0]['message']['content'] or '')


def case_judge(config: JudgeConfig, corpus: dict[str, Article] | None = None) -> Callable[[Case, str], bool | None]:
    """A judge for the runner: it looks up the articles each case expects."""
    corpus = corpus if corpus is not None else load_corpus()
    return lambda case, answer: judge(config, case.question, case.reference, answer, source_text(case.expected_sources, corpus))


def check_judge(config: JudgeConfig, path: Path = LABELLED_PATH) -> dict[str, object]:
    """Score the judge against hand labels."""
    corpus = load_corpus()
    items = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]
    human: list[bool] = []
    model: list[bool | None] = []
    disagreements: list[dict[str, object]] = []
    for item in items:
        verdict = judge(config, item['question'], item['reference'], item['answer'], source_text(item['sources'], corpus))
        label = item['label'] == 'correct'
        human.append(label)
        model.append(verdict)
        if verdict != label:
            disagreements.append({'id': item['id'], 'human': item['label'], 'judge': verdict, 'note': item.get('note', '')})
    agree = sum(h == m for h, m in zip(human, model))
    return {
        'model': config.model,
        'n': len(items),
        'agreement': agree / len(items),
        'agreement_ci95': wilson(agree, len(items)),
        'kappa': cohen_kappa(human, model),
        'unparseable': sum(m is None for m in model),
        # The costly mistake: the judge passes an answer a person marked wrong.
        'false_pass': sum(m is True and not h for h, m in zip(human, model)),
        'false_fail': sum(m is False and h for h, m in zip(human, model)),
        'disagreements': disagreements,
    }
