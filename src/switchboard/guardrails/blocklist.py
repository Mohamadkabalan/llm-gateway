"""``Blocklist``: refuses requests, or stops answers, that contain configured terms.

```yaml
guardrails:
  no-secrets-talk:
    plugin: switchboard.guardrails.blocklist:Blocklist
    config: { terms: ["project nightingale"], apply_to: [request, response] }
```

Terms match whole words, ignoring case. A request containing one gets a 400 naming the
guardrail, and the provider is never called. An answer containing one stops at that point
with ``finish_reason: "content_filter"``, and the term itself is never sent.
"""

import re
from collections.abc import Mapping
from typing import Any

from switchboard.guardrails.base import Block, RequestContext, ResponseFilter
from switchboard.guardrails.patterns import StreamMatcher
from switchboard.schemas.chat import ChatRequest

STAGES = frozenset({"request", "response"})
_BLOCK = "\0"  # stands in for a match; the filter blocks as soon as one is released


class Blocklist:
    def __init__(self, name: str, config: Mapping[str, Any]) -> None:
        unknown = set(config) - {"terms", "apply_to"}
        if unknown:
            raise ValueError(f"unknown option(s): {', '.join(sorted(unknown))}")
        terms = [str(t).strip() for t in config.get("terms", []) if str(t).strip()]
        if not terms:
            raise ValueError("terms must list at least one term")
        if any(len(t) > 200 for t in terms):
            raise ValueError("terms are at most 200 characters")
        stages = set(config.get("apply_to", ["request", "response"]))
        if not stages or not stages <= STAGES:
            raise ValueError("apply_to must be a non-empty subset of [request, response]")
        self.name = name
        self.stages = frozenset(stages)
        alternatives = "|".join(re.escape(t) for t in sorted(terms, key=len, reverse=True))
        self.pattern = re.compile(rf"(?<!\w)(?:{alternatives})(?!\w)", re.IGNORECASE)
        self.hold = max(len(t) for t in terms) + 1

    async def check_request(self, request: ChatRequest, ctx: RequestContext) -> ChatRequest | Block:
        if "request" not in self.stages:
            return request
        for message in request.messages:
            content = message.content
            texts = (
                [content]
                if isinstance(content, str)
                else [part.get("text", "") for part in content or []]
            )
            if any(self.pattern.search(str(t)) for t in texts):
                return Block("the request contains a blocked term")
        return request

    def response_filter(self, ctx: RequestContext) -> ResponseFilter | None:
        if "response" not in self.stages:
            return None
        return _BlockingFilter(self)


class _BlockingFilter:
    def __init__(self, blocklist: Blocklist) -> None:
        self._matcher = StreamMatcher(blocklist.pattern, lambda _: _BLOCK, blocklist.hold)

    def feed(self, text: str) -> str | Block:
        return self._check(self._matcher.feed(text))

    def flush(self) -> str | Block:
        return self._check(self._matcher.flush())

    @staticmethod
    def _check(text: str) -> str | Block:
        return Block("the answer contains a blocked term") if _BLOCK in text else text
