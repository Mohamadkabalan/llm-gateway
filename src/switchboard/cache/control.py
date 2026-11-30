"""The client's ``Cache-Control`` request header (PLAN.md §6).

* ``no-cache``: do not answer from the cache, but store the new answer;
* ``no-store``: neither read nor write;
* ``max-age=N``: accept only entries at most N seconds old (``max-age=0`` is a
  read-skip, like ``no-cache``).

Directives are case-insensitive and comma-separated; unknown ones are ignored.
"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CacheControl:
    no_cache: bool = False
    no_store: bool = False
    max_age: float | None = None

    @property
    def read(self) -> bool:
        return not (self.no_cache or self.no_store)

    @property
    def write(self) -> bool:
        return not self.no_store


def parse_cache_control(header: str | None) -> CacheControl:
    if not header:
        return CacheControl()
    no_cache = no_store = False
    max_age: float | None = None
    for part in header.split(","):
        name, _, value = part.strip().partition("=")
        match name.strip().lower():
            case "no-cache":
                no_cache = True
            case "no-store":
                no_store = True
            case "max-age":
                try:
                    seconds = int(value.strip().strip('"'))
                except ValueError:
                    continue
                if seconds >= 0:
                    max_age = float(seconds) if max_age is None else min(max_age, seconds)
    return CacheControl(no_cache, no_store, max_age)
