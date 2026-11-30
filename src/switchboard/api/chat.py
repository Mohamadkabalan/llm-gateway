"""``POST /v1/chat/completions``: authenticate, render a ``prompt_ref``, validate, route,
run the request guardrails, admit, look up the cache, then hand off.

Everything that can fail cheaply (auth, size, validation, routing, rate limits,
budgets, a guardrail block) fails here with a normal error response, and every refusal
after authentication is still recorded in the ledger. Request guardrails run before the
cache key is computed and before anything is sent upstream, so a redacted value never
reaches a cache key, a cached answer or a provider. A cache hit is replayed by
``CachedResponder``; otherwise the upstream work (retries, fallbacks, streaming) runs
in ``ChatResponder``, which stores the answer if the route caches.
"""

from fastapi import APIRouter, Request
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from starlette.responses import Response

from switchboard.accounting.ledger import output_estimate
from switchboard.api.admission import check_model_access, open_ledger, recorded
from switchboard.api.auth import authenticate
from switchboard.api.body import read_json
from switchboard.api.cached import CachedResponder
from switchboard.api.errors import GatewayError
from switchboard.api.prompts import apply_prompt_ref
from switchboard.api.responder import ChatResponder
from switchboard.api.tags import request_tags
from switchboard.cache import DISABLED, parse_cache_control
from switchboard.cache.embedder import Embedder
from switchboard.guardrails.base import RequestContext, ResponseGuard, check_request
from switchboard.observability.tracing import TRACER
from switchboard.routing.config import ModelKind
from switchboard.routing.table import ModelTarget, RouteRequest
from switchboard.schemas.chat import ChatRequest
from switchboard.schemas.events import Usage
from switchboard.state import get_state

router = APIRouter()

RESERVATION_MARGIN_S = 60.0  # how long past the request deadline a reservation lives


@router.post("/v1/chat/completions")
async def chat_completions(request: Request) -> Response:
    state = get_state(request)
    with TRACER.start_as_current_span("auth"):
        key = await authenticate(request, state.keys)
    snapshot = state.config.current  # this request keeps it, even across a reload
    ledger = open_ledger(state, request, key, endpoint="chat")
    with recorded(ledger):
        payload = await read_json(request, state.settings.max_request_bytes)
        if isinstance(payload, dict) and isinstance(payload.get("model"), str):
            ledger.describe(requested_model=payload["model"])
        if isinstance(payload, dict) and "prompt_ref" in payload:
            prompt = await apply_prompt_ref(payload, state.prompts)
            if prompt is not None:
                ledger.prompt = (prompt.name, prompt.version)
        tags = request_tags(request)
        chat = parse_chat_request(payload)
        ledger.describe(
            requested_model=chat.model, stream=chat.stream, end_user=chat.user, tags=tags
        )
        check_model_access(key, chat.model)
        route_request = RouteRequest(
            model=chat.model,
            kind=ModelKind.CHAT,
            chat=chat,
            key=key.key_name,
            team=key.team_name,
            tags=key.tags | tags,
            sticky_subject=str(key.key_id),
        )
        with TRACER.start_as_current_span("route") as span:
            plan = snapshot.table.plan(route_request)
            span.set_attribute("switchboard.route", plan.route or plan.requested)
            if plan.rule:
                span.set_attribute("switchboard.rule", plan.rule)
        guard_ctx = RequestContext(
            request_id=request.scope["state"]["request_id"],
            team=key.team_name,
            key=key.key_name,
            route=plan.route or plan.requested,
        )
        if plan.guardrails:
            with TRACER.start_as_current_span("guardrails"):
                chat = await check_request(plan.guardrails, chat, guard_ctx)
        primary = plan.primary
        with TRACER.start_as_current_span("admission"):
            await ledger.admit(
                plan,
                route_request.prompt_tokens,
                output_estimate(chat.output_limit, primary),
                hold_s=primary.timeouts.total + RESERVATION_MARGIN_S,
            )

    scope_state = request.scope["state"]
    guard = ResponseGuard.for_request(plan.guardrails, guard_ctx) if plan.guardrails else None
    lookup = DISABLED
    if plan.cache is not None:

        def charge(target: ModelTarget, tokens: int) -> None:
            ledger.add_side_usage(target, Usage(input=tokens))

        embed = Embedder(
            executor=state.executor,
            table=snapshot.table,
            adapters=snapshot.adapters,
            key=key,
            request_id=scope_state["request_id"],
            dimensions=state.settings.semantic_cache_dimensions,
            on_usage=charge,
        )
        control = parse_cache_control(request.headers.get("cache-control"))
        with TRACER.start_as_current_span("cache.lookup") as span:
            lookup = await state.cache.lookup(chat, plan, key, control, embed)
            span.set_attribute("switchboard.cache", lookup.status.value)
            if lookup.similarity is not None:
                span.set_attribute("switchboard.cache.similarity", lookup.similarity)
        if lookup.hit is not None:
            return CachedResponder(
                chat=chat,
                plan=plan,
                table=snapshot.table,
                lookup=lookup,
                lifecycle=state.lifecycle,
                received_at=scope_state["received_at"],
                log_fields=scope_state["log"],
                ledger=ledger,
                guard=guard,
            )
    return ChatResponder(
        chat=chat,
        plan=plan,
        executor=state.executor,
        adapters=snapshot.adapters,
        request_id=scope_state["request_id"],
        scope=str(key.team_id),  # thinking-sidecar entries never cross teams
        lifecycle=state.lifecycle,
        received_at=scope_state["received_at"],
        log_fields=scope_state["log"],
        ledger=ledger,
        cache=lookup,
        guard=guard,
    )


def parse_chat_request(payload: object) -> ChatRequest:
    try:
        chat = ChatRequest.model_validate(payload)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors(include_url=False)) from None
    # The normalized event model carries one choice and no logprobs, so these would be
    # silently wrong rather than unsupported. Refuse them clearly instead.
    if chat.n is not None and chat.n > 1:
        raise GatewayError(400, "n > 1 is not supported.", param="n", code="unsupported_parameter")
    if chat.logprobs:
        raise GatewayError(
            400, "logprobs is not supported.", param="logprobs", code="unsupported_parameter"
        )
    return chat
