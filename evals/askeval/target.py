"""The system under test: stillwiki's POST /api/ask, called over HTTP."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class AskResult:
    answer: str | None
    # Slugs of the articles retrieval returned. The endpoint returns them even
    # when the model declines to answer, so this is "retrieved", not "cited".
    sources: tuple[str, ...]
    latency_s: float
    error: str | None = None


class Target(Protocol):
    def ask(self, question: str, token: str | None = None) -> AskResult: ...


class HttpTarget:
    def __init__(self, base_url: str, lang: str = 'en', timeout_s: float = 120.0) -> None:
        self.url = base_url.rstrip('/') + '/api/ask'
        self.lang = lang
        self.timeout_s = timeout_s

    def ask(self, question: str, token: str | None = None) -> AskResult:
        headers = {'content-type': 'application/json'}
        if token:
            headers['authorization'] = f'Bearer {token}'
        body = json.dumps({'question': question, 'lang': self.lang}).encode()
        request = urllib.request.Request(self.url, data=body, headers=headers, method='POST')
        started = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                payload = json.loads(response.read())
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors='replace')[:300]
            return AskResult(None, (), time.perf_counter() - started, f'HTTP {e.code}: {detail}')
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            return AskResult(None, (), time.perf_counter() - started, f'{type(e).__name__}: {e}')
        answer = payload.get('answer')
        sources = tuple(s['slug'] for s in payload.get('sources') or ())
        return AskResult(answer or None, sources, time.perf_counter() - started)
