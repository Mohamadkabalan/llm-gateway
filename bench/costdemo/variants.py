"""Lexical paraphrases for the cost demo's workload (standard library only).

A paraphrase is the same question written slightly differently: other casing, no final
punctuation, a polite prefix or suffix. An exact cache misses all of them; the
semantic cache's bag-of-words stand-in (``fake-embed-bow``) sees the same words. Real
users paraphrase far more freely, so configuration D's numbers are illustrative.

Variant 0 is the original. The replay client imports this module from the mounted
directory, so it must not depend on anything outside the standard library.
"""

from collections.abc import Callable

_REWRITES: tuple[Callable[[str], str], ...] = (
    lambda p: p,  # 0: the original
    lambda p: p.lower(),
    lambda p: p.rstrip(" ?.!").lower(),
    lambda p: "Please answer this: " + p,
    lambda p: "Quick question - " + p,
    lambda p: p + " Thanks!",
    lambda p: "Can you tell me: " + p[:1].lower() + p[1:],
)
VARIANTS = len(_REWRITES) - 1  # paraphrases are 1..VARIANTS


def apply(prompt: str, variant: int) -> str:
    if not 0 <= variant <= VARIANTS:
        raise ValueError(f"unknown variant {variant}")
    return _REWRITES[variant](prompt)
