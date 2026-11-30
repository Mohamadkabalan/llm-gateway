"""Building guardrails from ``routing.yaml``: import the plugin, construct it, check it.

Plugins are built when the config loads (at startup and on every reload), so a wrong
path or a bad option is a config error with its YAML line, and an invalid reload keeps
the previous config, as for any other config error.
"""

import importlib

from switchboard.guardrails.base import Guardrail
from switchboard.routing.config import GuardrailConfig


def build_guardrail(name: str, config: GuardrailConfig) -> Guardrail:
    """Raises ``ValueError`` with a readable reason on any problem."""
    module_path, _, attribute = config.plugin.partition(":")
    try:
        module = importlib.import_module(module_path)
    except ImportError as exc:
        raise ValueError(f"cannot import {module_path}: {exc}") from None
    factory = getattr(module, attribute, None)
    if factory is None or not callable(factory):
        raise ValueError(f"{module_path} has no class {attribute}")
    try:
        instance = factory(name, config.config)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid config for {config.plugin}: {exc}") from None
    if not isinstance(instance, Guardrail):
        raise ValueError(
            f"{config.plugin} is not a guardrail (it needs name, check_request and response_filter)"
        )
    return instance
