"""Prompts on the data plane (PLAN.md §12).

* ``GET /v1/prompts/{name}?version=3`` or ``?label=staging`` (default label:
  ``production``) returns a version's template, for clients that render it themselves.
  Any valid virtual key may read prompts.
* ``prompt_ref`` in a chat request renders a version on the server:

  ```json
  {"model": "smart",
   "prompt_ref": {"name": "support-triage", "label": "production",
                  "variables": {"product": "Switchboard", "question": "..."}},
   "messages": [{"role": "user", "content": "optional extra turns"}]}
  ```

  The rendered messages come first, followed by any ``messages`` the request has.
  ``prompt_ref`` is removed before the request goes anywhere, and the ledger row
  records the prompt's name and version.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from switchboard.api.auth import authenticate
from switchboard.api.errors import GatewayError, ORJSONResponse
from switchboard.observability.metrics import PROMPT_RESOLUTIONS
from switchboard.prompts.store import DEFAULT_LABEL, PromptStore, PromptStoreError, PromptVersion
from switchboard.prompts.template import RenderError, render
from switchboard.state import get_state

router = APIRouter()


class PromptRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    version: int | None = Field(default=None, ge=1)
    label: str | None = Field(default=None, min_length=1, max_length=32)
    variables: dict[str, Any] = Field(default_factory=dict)


async def resolve(
    store: PromptStore, name: str, version: int | None, label: str | None
) -> PromptVersion:
    if version is not None and label is not None:
        raise GatewayError(
            400,
            "Give a prompt version or a label, not both.",
            param="prompt_ref",
            code="invalid_prompt_ref",
        )
    try:
        found = await store.resolve(name, version=version, label=label)
    except PromptStoreError:
        PROMPT_RESOLUTIONS.labels("unavailable").inc()
        raise GatewayError(
            503,
            "The prompt registry is unavailable; try again shortly.",
            error_type="server_error",
            code="prompts_unavailable",
        ) from None
    if found is None:
        PROMPT_RESOLUTIONS.labels("not_found").inc()
        which = f"version {version}" if version is not None else f"label '{label or DEFAULT_LABEL}'"
        raise GatewayError(
            404,
            f"The prompt '{name}' has no {which}.",
            error_type="invalid_request_error",
            param="prompt_ref",
            code="prompt_not_found",
        )
    return found


async def apply_prompt_ref(payload: dict[str, Any], store: PromptStore) -> PromptVersion | None:
    """Replace ``prompt_ref`` in a chat request body with the rendered messages."""
    raw = payload.pop("prompt_ref", None)
    if raw is None:
        return None
    try:
        ref = PromptRef.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors(include_url=False)[0]
        where = ".".join(str(p) for p in first["loc"])
        raise GatewayError(
            400,
            f"Invalid prompt_ref{'.' + where if where else ''}: {first['msg']}",
            param="prompt_ref",
            code="invalid_prompt_ref",
        ) from None
    found = await resolve(store, ref.name, ref.version, ref.label)
    try:
        rendered = render(found.template, ref.variables)
    except RenderError as exc:
        PROMPT_RESOLUTIONS.labels("invalid_variables").inc()
        raise GatewayError(
            400,
            f"Prompt '{found.name}' version {found.version}: {exc}.",
            param="prompt_ref.variables",
            code="invalid_prompt_variables",
        ) from None
    extra = payload.get("messages")
    payload["messages"] = rendered + (extra if isinstance(extra, list) else [])
    PROMPT_RESOLUTIONS.labels("rendered").inc()
    return found


@router.get("/v1/prompts/{name}")
async def get_prompt(
    name: str,
    request: Request,
    version: Annotated[int | None, Query(ge=1)] = None,
    label: Annotated[str | None, Query(min_length=1, max_length=32)] = None,
) -> ORJSONResponse:
    state = get_state(request)
    await authenticate(request, state.keys)
    found = await resolve(state.prompts, name, version, label)
    PROMPT_RESOLUTIONS.labels("fetched").inc()
    request.scope["state"]["log"].update(prompt=found.name, prompt_version=found.version)
    return ORJSONResponse(
        {
            "object": "prompt",
            "name": found.name,
            "version": found.version,
            "label": found.label,
            "variables": list(found.template.variables),
            "messages": found.template.to_json(),
        }
    )
