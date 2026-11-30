"""Regex matching over a stream that arrives in arbitrary chunks.

``StreamMatcher`` keeps back the last ``hold`` characters of what it has seen, because a
match may still be growing there, and releases the rest with every match inside it
handled: replaced (redaction) or reported (blocking). It also keeps ``context`` already
released characters to the left, so lookbehinds see the same text they would in one
piece.

The result is the same as applying the pattern to the whole text at once, chunk
boundaries anywhere, for every match shorter than ``hold`` characters. The tests check
this with random splits. A longer match can be released in part before its end
arrives, which is the documented limit.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass

DEFAULT_HOLD = 64
_CONTEXT = 64

type Replace = Callable[[re.Match[str]], str]


@dataclass(slots=True)
class StreamMatcher:
    pattern: re.Pattern[str]
    replace: Replace  # what a match becomes in the output
    hold: int = DEFAULT_HOLD
    matches: int = 0  # how many matches were handled
    _context: str = ""
    _pending: str = ""

    def feed(self, text: str) -> str:
        self._pending += text
        return self._release(final=False)

    def flush(self) -> str:
        return self._release(final=True)

    def _release(self, *, final: bool) -> str:
        hay = self._context + self._pending
        offset = len(self._context)
        cut = len(hay) if final else max(offset, len(hay) - self.hold)
        out: list[str] = []
        position = offset
        for match in self.pattern.finditer(hay):
            if match.start() < offset:
                continue  # already released, with the text before it
            if not final and match.end() > cut:
                cut = min(cut, match.start())  # may still grow: hold it whole
                break
            if match.start() >= cut:
                break
            out.append(hay[position : match.start()])
            out.append(self.replace(match))
            position = match.end()
            self.matches += 1
        out.append(hay[position:cut])
        self._context = hay[max(0, cut - _CONTEXT) : cut]
        self._pending = hay[cut:]
        return "".join(out)


def apply_all(pattern: re.Pattern[str], replace: Replace, text: str) -> tuple[str, int]:
    """The same transformation on a whole text: the reference for streams."""
    count = 0

    def sub(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return replace(match)

    return pattern.sub(sub, text), count
