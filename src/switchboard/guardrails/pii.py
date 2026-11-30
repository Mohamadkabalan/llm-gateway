"""``PIIRedactor``: replaces email addresses and phone numbers with ``[EMAIL]`` and
``[PHONE]``, in requests before they reach the provider and in responses as they stream.

```yaml
guardrails:
  pii_redaction:
    plugin: switchboard.guardrails.pii:PIIRedactor
    config: { entities: [email, phone], apply_to: [request, response] }
```

Requests are redacted before the cache key is computed, so cache keys, cached answers and
the provider never see the original values. Every message's text is covered (string
content and text parts). Tool-call arguments and tool definitions are not.

This is regex matching, not data-loss prevention. ``tests/unit/test_guardrails.py``
records what it catches and what it misses (its corpus is the documentation). Use a
dedicated DLP service when a miss would matter.
"""

import re
from collections.abc import Mapping
from typing import Any

from switchboard.guardrails.base import Block, RequestContext, ResponseFilter
from switchboard.guardrails.patterns import DEFAULT_HOLD, StreamMatcher, apply_all
from switchboard.observability.metrics import GUARDRAIL_ACTIONS
from switchboard.schemas.chat import ChatMessage, ChatRequest

# An address: a local part, "@", then dot-separated labels ending in a 2-24 letter TLD.
EMAIL = (
    r"(?<![\w.%+-])[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}"
    r"@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,24}(?![\w-])"
)
# A phone number, written the way people write them:
# * E.164: + and 8-15 digits ("+14155552671");
# * an optional country code, then a 2-4 digit area code (optionally in parentheses)
#   and two more groups of 3-4 digits, with separators ("(415) 555-2671",
#   "+44 20 7946 0958", "020-7946-0958").
# Separators are required between groups, so long digit runs such as order numbers are
# not phone numbers; dotted runs that look like IP addresses or versions are excluded.
PHONE = (
    r"(?<![\w+.])(?:"
    r"\+\d{8,15}"
    r"|(?:\+\d{1,3}[ .-]?)?(?:\(\d{2,4}\)[ .-]?|\d{2,4}[ .-])\d{3,4}[ .-]\d{3,4}"
    r")(?![\w]|\.\d)"
)
ENTITIES = {"email": (EMAIL, "[EMAIL]"), "phone": (PHONE, "[PHONE]")}
STAGES = frozenset({"request", "response"})


class PIIRedactor:
    def __init__(self, name: str, config: Mapping[str, Any]) -> None:
        unknown = set(config) - {"entities", "apply_to", "holdback"}
        if unknown:
            raise ValueError(f"unknown option(s): {', '.join(sorted(unknown))}")
        entities = list(config.get("entities", ["email", "phone"]))
        bad = [e for e in entities if e not in ENTITIES]
        if bad or not entities:
            raise ValueError(f"entities must be a non-empty subset of {sorted(ENTITIES)}")
        stages = set(config.get("apply_to", ["request", "response"]))
        if not stages or not stages <= STAGES:
            raise ValueError("apply_to must be a non-empty subset of [request, response]")
        hold = int(config.get("holdback", DEFAULT_HOLD))
        if not 16 <= hold <= 4096:
            raise ValueError("holdback must be between 16 and 4096 characters")
        self.name = name
        self.stages = frozenset(stages)
        self.hold = hold
        self._labels = {entity: ENTITIES[entity][1] for entity in entities}
        self.pattern = re.compile(
            "|".join(f"(?P<{entity}>{ENTITIES[entity][0]})" for entity in entities)
        )

    def replace(self, match: re.Match[str]) -> str:
        return self._labels[match.lastgroup or ""]

    def redact(self, text: str) -> tuple[str, int]:
        return apply_all(self.pattern, self.replace, text)

    async def check_request(self, request: ChatRequest, ctx: RequestContext) -> ChatRequest | Block:
        if "request" not in self.stages:
            return request
        total = 0
        messages: list[ChatMessage] = []
        for message in request.messages:
            content, count = self._redact_content(message.content)
            total += count
            messages.append(message.model_copy(update={"content": content}) if count else message)
        if not total:
            return request
        GUARDRAIL_ACTIONS.labels(self.name, "request", "redacted").inc(total)
        return request.model_copy(update={"messages": messages})

    def _redact_content(self, content: Any) -> tuple[Any, int]:
        if isinstance(content, str):
            return self.redact(content)
        if not isinstance(content, list):
            return content, 0
        total = 0
        parts = []
        for part in content:
            if (
                isinstance(part, dict)
                and part.get("type") == "text"
                and isinstance(part.get("text"), str)
            ):
                text, count = self.redact(part["text"])
                total += count
                parts.append({**part, "text": text} if count else part)
            else:
                parts.append(part)
        return parts, total

    def response_filter(self, ctx: RequestContext) -> ResponseFilter | None:
        if "response" not in self.stages:
            return None
        return _RedactingFilter(self)


class _RedactingFilter:
    def __init__(self, redactor: PIIRedactor) -> None:
        self._name = redactor.name
        self._matcher = StreamMatcher(redactor.pattern, redactor.replace, redactor.hold)

    def feed(self, text: str) -> str | Block:
        return self._matcher.feed(text)

    def flush(self) -> str | Block:
        out = self._matcher.flush()
        if self._matcher.matches:
            GUARDRAIL_ACTIONS.labels(self._name, "response", "redacted").inc(self._matcher.matches)
        return out
