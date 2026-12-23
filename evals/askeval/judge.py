"""An LLM judge for answer correctness, and the check that decides whether to trust it.

The string graders in graders.py only see whether the expected fact appears.
The judge reads the whole answer against a reference, so it can catch an answer
that names the right figure and then contradicts it. A judge is a model too, so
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

from .cases import ROOT
from .stats import cohen_kappa, wilson

LABELLED_PATH = ROOT / 'cases' / 'judge_labelled.jsonl'

PROMPT = """You are grading an answer from a knowledge base assistant.

Question: {question}
Reference answer: {reference}
Assistant's answer: {answer}

The answer is "correct" if it states every fact in the reference answer and says nothing that contradicts it. Extra detail is fine when it does not contradict the reference. Different wording, units written out, or a different order are fine.
The answer is "incorrect" if a fact from the reference is missing or wrong, if it contradicts the reference, or if it does not answer the question.

Reply with one JSON object and nothing else: {{"verdict": "correct" or "incorrect", "reason": "one short sentence"}}"""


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
    if match:
        try:
            verdict = str(json.loads(match.group(0)).get('verdict', '')).strip().lower()
        except json.JSONDecodeError:
            verdict = ''
        if verdict in ('correct', 'incorrect'):
            return verdict == 'correct'
    return None


def judge(config: JudgeConfig, question: str, reference: str, answer: str) -> bool | None:
    body = {
        'model': config.model,
        'temperature': 0,
        'messages': [{'role': 'user', 'content': PROMPT.format(question=question, reference=reference, answer=answer)}],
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


def check_judge(config: JudgeConfig, path: Path = LABELLED_PATH) -> dict[str, object]:
    """Score the judge against hand labels."""
    items = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]
    human: list[bool] = []
    model: list[bool | None] = []
    disagreements: list[dict[str, object]] = []
    for item in items:
        verdict = judge(config, item['question'], item['reference'], item['answer'])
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
