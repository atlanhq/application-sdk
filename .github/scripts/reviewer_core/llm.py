"""The one way a reviewer talks to a model: Atlan Model Gateway's OpenAI-compatible
`/v1/responses` (or `/v1/chat/completions`), with the spend cap enforced here in code.

Every call is priced BEFORE it is sent (prompt upper bound × input price +
`max_tokens` × output price) and refused if it could take the run past its
budget; the actual cost the gateway reports (or the list-price cost) is then booked. A prompt cannot talk
its way past this, and neither can a model that keeps calling tools.

Retries are for transport weather only — 5xx, a rate-limit 429, a timeout —
and are bounded. An attempt that may have been billed (a 5xx, a cut stream, a
timeout) is booked at its worst case before a retry reserves again. A budget-exceeded 429 is deterministic and is never retried:
the September incident that re-dispatched into a spent key, hour after hour,
is the case this exists to make impossible.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, cast

from .identity import Identity
from .typed import EMPTY


class LLMError(RuntimeError):
    """A broken request or an exhausted retry budget."""


class BudgetExhausted(LLMError):
    """This run (or the gateway key) cannot afford the next call."""


class FatalRequestError(LLMError):
    """The reviewer sent something the gateway will always refuse (bad key, alias,
    request shape or size). The whole run stops; nothing is retried."""


class ContentRejected(FatalRequestError):
    """The model provider refused THIS request's content (gateway reason
    `provider_rejected`). Deterministic: the same prompt is refused again, so it
    is never retried. But it is about this prompt, not the reviewer's request shape, so
    unlike its parent it does not stop the run: the other bundles still review.

    Carries what is safe to report about the refused request (its size and the
    gateway's full error body, key-redacted), never the prompt itself."""

    def __init__(
        self,
        message: str,
        *,
        stage: str,
        error: str,
        request_chars: int,
        input_tokens_est: int,
    ) -> None:
        super().__init__(message)
        self.stage = stage
        self.error = error
        self.request_chars = request_chars
        self.input_tokens_est = input_tokens_est


# The gateway's `error.reason` when the upstream provider refused the request.
PROVIDER_REJECTED = "provider_rejected"


# Secret values this process holds (the gateway key). `redact` masks each one
# wherever it appears, whatever its shape: a key need not start with `sk-`, and a
# gateway or proxy can echo the submitted key back in an error body.
_SECRETS: set[str] = set()


def register_secret(value: str) -> None:
    """Have `redact` mask `value` from now on. Called with the gateway key.

    Any non-empty value, however short: a short key is still a key, and an
    over-eager mask in an error message costs far less than a leaked one."""
    if value:
        _SECRETS.add(value)


def redact(text: str) -> str:
    """An error body as it may be recorded: whitespace collapsed, every registered
    secret and any key-shaped token masked. Never truncated: a cut-off error body
    is what made a refused request undiagnosable (the run report is the place to
    read it whole)."""
    for secret in sorted(_SECRETS, key=len, reverse=True):
        text = text.replace(secret, "[key]")
    return re.sub(r"sk-[A-Za-z0-9._-]+", "sk-…", " ".join(text.split()))


# Cloudflare in front of the gateway bans known script signatures, Python's
# default "Python-urllib/3.x" among them (error 1010, seen on the first live
# runs: every call 403'd while curl from a laptop worked). Every request a reviewer
# makes to the gateway carries its own `Identity.user_agent` instead.


def prompt_view(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Messages as they count toward size estimates: without the raw Responses
    output items (`_items`), whose encrypted reasoning is a large opaque blob
    that would otherwise trip the context ceiling and inflate reservations.
    The same turn's text and tool calls are still counted via content/tool_calls."""
    return [{k: v for k, v in m.items() if k != "_items"} for m in messages]


def assistant_turn(comp: Completion) -> dict[str, Any]:
    """The assistant message to append after a completion — carrying the raw
    Responses items when there are any, so reasoning survives across turns."""
    msg: dict[str, Any] = {"role": "assistant", "content": comp.content or None}
    if comp.tool_calls:
        msg["tool_calls"] = comp.tool_calls
    if comp.message.get("_items"):
        msg["_items"] = comp.message["_items"]
    return msg


def estimate_tokens(text: str) -> int:
    # ~3.5 chars/token for code-heavy English; deliberately pessimistic so the
    # pre-call estimate errs toward refusing, not overspending.
    return int(len(text) / 3.5) + 1


def token_bound(text: str) -> int:
    """The most tokens `text` can be: one per UTF-8 byte, since every token of a
    byte-level tokenizer covers at least one byte. `estimate_tokens` is an
    average, and a token-dense prompt (fragmented code, hashes, non-ASCII)
    beats it; the reservation against the cap must not be beaten, so it counts
    with this. Sizing (bundles, the context ceiling) keeps the estimate."""
    return len(text.encode("utf-8")) + 1


@dataclass
class Price:
    input_per_mtok: float
    cached_input_per_mtok: float
    output_per_mtok: float
    cache_write_per_mtok: float | None = None  # default: 1.25x input (OpenAI, GPT-5.6+)

    @property
    def prompt_ceiling(self) -> float:
        """The most a prompt token can cost: an uncached write, never less than input."""
        return max(
            self.input_per_mtok, self.cache_write_per_mtok or self.input_per_mtok * 1.25
        )


@dataclass
class Ledger:
    """Spend for one PR across every call in every round. Serialised into the
    PR's state marker so round N sees what rounds 1..N-1 already spent."""

    cap_usd: float
    spent_usd: float = 0.0
    reserved_usd: float = 0.0
    failed_requests: int = 0
    calls: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    by_stage: dict[str, float] = field(default_factory=dict)

    _lock: threading.Lock = field(
        default_factory=threading.Lock, repr=False, compare=False
    )

    @property
    def remaining(self) -> float:
        return max(self.cap_usd - self.spent_usd - self.reserved_usd, 0.0)

    def reserve(self, amount: float) -> bool:
        """Hold `amount` against the cap for an in-flight call. Concurrent
        bundles each reserve their worst case first, so together they can
        never overshoot the cap, whatever the concurrency."""
        with self._lock:
            if amount > self.cap_usd - self.spent_usd - self.reserved_usd:
                return False
            self.reserved_usd += amount
            return True

    def release(self, amount: float) -> None:
        with self._lock:
            self.reserved_usd = max(self.reserved_usd - amount, 0.0)

    def settle(self, stage: str, amount: float) -> None:
        """Turn `amount` of a reservation into spend, with no usage to book: an
        attempt that failed after the provider may have generated tokens. Only
        the money is booked: it is not a call, and it has no token counts."""
        with self._lock:
            self.reserved_usd = max(self.reserved_usd - amount, 0.0)
            self.spent_usd += amount
            self.by_stage[stage] = self.by_stage.get(stage, 0.0) + amount

    def book(self, stage: str, cost: float, usage: dict[str, Any]) -> None:
        with self._lock:
            self._book(stage, cost, usage)

    def _book(self, stage: str, cost: float, usage: dict[str, Any]) -> None:
        self.spent_usd += cost
        self.calls += 1
        self.input_tokens += int(usage.get("prompt_tokens") or 0)
        self.output_tokens += int(usage.get("completion_tokens") or 0)
        details = usage.get("prompt_tokens_details") or EMPTY
        self.cached_tokens += int(details.get("cached_tokens") or 0)
        self.by_stage[stage] = self.by_stage.get(stage, 0.0) + cost

    @property
    def cache_hit_rate(self) -> float:
        return self.cached_tokens / self.input_tokens if self.input_tokens else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "cap_usd": self.cap_usd,
            "spent_usd": round(self.spent_usd, 6),
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "cached_tokens": self.cached_tokens,
            "output_tokens": self.output_tokens,
            "failed_requests": self.failed_requests,
            "by_stage": {k: round(v, 6) for k, v in self.by_stage.items()},
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any], cap_usd: float) -> Ledger:
        return cls(
            cap_usd=cap_usd,
            spent_usd=float(d.get("spent_usd", 0.0)),
            calls=int(d.get("calls", 0)),
            input_tokens=int(d.get("input_tokens", 0)),
            cached_tokens=int(d.get("cached_tokens", 0)),
            output_tokens=int(d.get("output_tokens", 0)),
            failed_requests=int(d.get("failed_requests", 0)),
            by_stage=dict(d.get("by_stage", {})),
        )


@dataclass
class Completion:
    content: str
    tool_calls: list[dict[str, Any]]
    usage: dict[str, Any]
    cost: float
    finish_reason: str
    message: dict[str, Any]


# Model Gateway names why it refused in `error.reason`. A 429 is either a spent
# budget (never clears before the monthly reset) or a rate limit (retry).
_BUDGET_REASONS = frozenset({"budget_exceeded"})
_RETRYABLE_REASONS = frozenset({"metering_rate_limited", "provider_throttled"})

# The gateway's spend endpoint, relative to the gateway's origin (not the /openai base).
BUDGET_PATH = "/registry/v1/policies/effective?meter=model.cost"
NANO_USD = 1e9

_BUDGET_MARKERS = (
    "budget",
    "spend cap",
    "exceeded your",
    "max_budget",
    "insufficient_quota",
)


def _error_reason(body: str) -> str:
    try:
        err = json.loads(body).get("error") or {}
    except (ValueError, AttributeError):
        return ""
    if not isinstance(err, dict):
        return ""
    fields = cast(dict[str, Any], err)
    return str(fields.get("reason") or fields.get("code") or "")


def _is_budget_error(body: str) -> bool:
    reason = _error_reason(body)
    if reason in _BUDGET_REASONS:
        return True
    if reason in _RETRYABLE_REASONS:
        return False
    low = body.lower()
    return any(m in low for m in _BUDGET_MARKERS)


# Model Gateway prices every response in this header: USD per million tokens,
# `input`/`output` always, `cache_read`/`cache_write` when the model has them.
PRICE_HEADER = "x-gateway-model-price"


def _rate(price: dict[str, Any], name: str) -> float | None:
    v = price.get(name)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def gateway_cost(header: str | None, usage: dict[str, Any]) -> float | None:
    """What the gateway's price header charges for `usage`; None when the header
    is absent or unreadable (the list price in config is booked instead). On the
    OpenAI route `prompt_tokens` already counts the cached tokens. A cache rate
    the header omits falls back to the input rate, never to free.

    The usage does not say which uncached prompt tokens were written to the
    cache, so when the header prices `cache_write` above `input` every uncached
    prompt token is booked at the write rate: the ledger may overstate a call,
    never understate it, so the per-PR cap still holds."""
    try:
        raw = json.loads(header) if header else None
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    price = cast(dict[str, Any], raw)
    rate_in, rate_out = _rate(price, "input"), _rate(price, "output")
    if rate_in is None or rate_out is None:
        return None
    prompt = int(usage.get("prompt_tokens") or 0)
    details = cast(dict[str, Any], usage.get("prompt_tokens_details") or {})
    cached = int(details.get("cached_tokens") or 0)
    out = int(usage.get("completion_tokens") or 0)
    rate_cached = _rate(price, "cache_read")
    rate_write = _rate(price, "cache_write")
    rate_uncached = rate_in if rate_write is None else max(rate_in, rate_write)
    return (
        max(prompt - cached, 0) * rate_uncached
        + cached * (rate_in if rate_cached is None else rate_cached)
        + out * rate_out
    ) / 1e6


# Responses stream events that end a stream with the whole response object, the
# same object a non-streaming call returns; and the ones that end it with an error.
_STREAM_DONE = frozenset({"response.completed", "response.incomplete"})
_STREAM_FAILED = frozenset({"response.failed", "error"})
_STREAM_PARAM = re.compile(r"\bstream(ing)?\b")


def read_stream(lines: Any) -> tuple[int, str]:
    """A Responses server-sent-event stream, read to its end, as (status, body).

    The final `response.completed` (or `response.incomplete`) event carries the full
    response object, so it is returned as the body a non-streaming call would have
    returned and everything downstream is unchanged. A `response.failed` / `error`
    event is a 502 (provider weather: retried). A stream that ends without either
    is a transport failure (status 0: retried).

    Model Gateway cuts a non-streaming request at 90 s, but keeps a stream alive
    while the model is still reasoning; that is the reason to stream at all."""
    final: Any = None
    failed: Any = None
    data: list[str] = []

    def flush() -> None:
        nonlocal final, failed
        payload = "\n".join(data)
        data.clear()
        if not payload or payload == "[DONE]":
            return
        try:
            event = json.loads(payload)
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        ev = cast(dict[str, Any], event)
        kind = str(ev.get("type") or "")
        if kind in _STREAM_DONE and isinstance(ev.get("response"), dict):
            final = ev["response"]
        elif kind in _STREAM_FAILED:
            failed = ev

    for raw in lines:
        line = (
            raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        ).rstrip("\r\n")
        if line.startswith("data:"):
            data.append(line[5:].lstrip())
        elif not line:
            flush()
    flush()
    if final is not None:
        return 200, json.dumps(final)
    if failed is not None:
        return 502, json.dumps(failed)
    return 0, "transport: the stream ended before the response completed"


def _least_remaining(data: Any) -> float | None:
    """The smallest `remaining` (nano-USD) across every budget that applies to
    the key, wherever the policies response nests them; None if it names none."""
    found: list[float] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            obj = cast(dict[str, Any], node)
            v = obj.get("remaining")
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                found.append(float(v))
            for child in obj.values():
                walk(child)
        elif isinstance(node, list):
            for child in cast(list[Any], node):
                walk(child)

    walk(data)
    return min(found) if found else None


def _sent_effort(body: dict[str, Any]) -> str:
    """The reasoning effort a request body carries, or "" when it carries none."""
    return str(
        (body.get("reasoning") or EMPTY).get("effort")
        or body.get("reasoning_effort")
        or ""
    )


class Client:
    """One model endpoint, shared by every stage and bundle of a run.

    Failed requests cost money and time too, so the client is built to make
    as few as possible:

    - `preflight()` checks the key and model with the gateway's free
      endpoints before the first completion — a wrong alias or a spent key
      stops the run at zero requests, instead of failing N parallel calls.
    - A circuit breaker is shared by all threads: after
      `max_consecutive_failures` failed attempts in a row anywhere in the
      run, every later call is refused without being sent.
    - 429s wait for the gateway's `Retry-After` (capped), not a blind backoff.
    - A 400 that names a parameter the gateway does not accept is learnt
      once: that parameter is dropped (or `tool_choice: required` downgraded)
      for the rest of the run, so it fails one request, not every request.
    - A budget-exceeded response is never retried.
    """

    # Optional request parameters the client may drop if the gateway rejects them.
    DROPPABLE = ("prompt_cache_key", "reasoning_effort", "temperature")
    # Reasoning levels, highest first: a rejected level steps down one rung.
    EFFORT_LADDER = ("max", "xhigh", "high", "medium", "low", "none")
    # Client errors: the request, key or alias is wrong. Never retried; they stop the run.
    FATAL = frozenset({400, 401, 403, 404, 405, 413, 422})

    def __init__(
        self,
        *,
        identity: Identity,
        model: str,
        price: Price,
        ledger: Ledger,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout_s: float = 300.0,  # max reasoning effort is slower per call
        max_retries: int = 2,
        max_consecutive_failures: int = 3,
        max_retry_after_s: float = 30.0,
        reasoning_effort: str | None = None,
        api: str = "chat",
        transport: Any = None,
        meta_transport: Any = None,
    ) -> None:
        self.identity = identity
        self.model = model
        self.price = price
        self.ledger = ledger
        self.base_url = (
            base_url or os.environ.get("MODEL_GATEWAY_BASE_URL") or ""
        ).rstrip("/")
        self.api_key = api_key or os.environ.get(identity.gateway_key_env) or ""
        register_secret(self.api_key)
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        self.max_consecutive_failures = max_consecutive_failures
        self.max_retry_after_s = max_retry_after_s
        self.reasoning_effort = reasoning_effort
        # "responses" is the only API on which reasoning models reason AND call tools
        # (Chat Completions requires reasoning_effort "none" with tools). `fell_back`
        # records a one-time switch to chat when the gateway has no /v1/responses.
        self.api = api
        self.fell_back = ""
        self.diagnostics: list[str] = []  # what answered an unexpected preflight status
        self.stop_reason = (
            ""  # why the breaker was opened, when a fatal error opened it
        )
        # Observability: one record per request attempt (never prompts, code or the key),
        # plus an optional live sink the CLI points at the job log.
        self.calls: list[dict[str, Any]] = []
        self.log: Any = None
        self._calls_lock = threading.Lock()
        self._transport = transport or self._http
        self._meta = meta_transport or self._http_get
        self.unsupported: set[str] = set()
        self.required_tool_choice_ok = True
        self._fail_streak = 0
        self._breaker_lock = threading.Lock()

    @property
    def send_cache_key(self) -> bool:
        return "prompt_cache_key" not in self.unsupported

    def effective_effort(self, override: str | None = None) -> str | None:
        """The effort one call is sent with: the lower of the client's and
        `override`. An override never raises it, so it never turns reasoning
        back on after the chat fallback set "none" (chat calls tools only
        without reasoning), and never undoes a level the gateway refused."""
        base = self.reasoning_effort
        if not override or not base or base == "none":
            return base
        ladder = self.EFFORT_LADDER
        if override not in ladder or base not in ladder:
            return base
        return ladder[max(ladder.index(base), ladder.index(override))]

    # ---- pricing -------------------------------------------------------
    def worst_case_cost(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        max_tokens: int,
    ) -> float:
        prompt = json.dumps(prompt_view(messages)) + (
            json.dumps(tools) if tools else ""
        )
        return (
            token_bound(prompt) * self.price.prompt_ceiling
            + max_tokens * self.price.output_per_mtok
        ) / 1e6

    def actual_cost(self, usage: dict[str, Any], reported: float | None) -> float:
        if reported is not None and reported > 0:
            return reported
        prompt = int(usage.get("prompt_tokens") or 0)
        cached = int(
            (usage.get("prompt_tokens_details") or EMPTY).get("cached_tokens") or 0
        )
        out = int(usage.get("completion_tokens") or 0)
        return (
            (prompt - cached) * self.price.input_per_mtok
            + cached * self.price.cached_input_per_mtok
            + out * self.price.output_per_mtok
        ) / 1e6

    # ---- transport -----------------------------------------------------
    def _root(self) -> str:
        if not self.base_url or not self.api_key:
            raise LLMError(
                "Model Gateway is not configured: set MODEL_GATEWAY_BASE_URL and "
                f"{self.identity.gateway_key_env}."
            )
        return self.base_url.removesuffix("/v1")

    def _http(self, body: dict[str, Any]) -> tuple[int, dict[str, str], str]:
        req = urllib.request.Request(
            self._root()
            + ("/v1/responses" if self.api == "responses" else "/v1/chat/completions"),
            data=json.dumps(body).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "User-Agent": self.identity.user_agent,
            },
            method="POST",
        )
        try:
            # `timeout` bounds each read, not the whole call: a stream that keeps
            # sending events may run past it, which is the point of streaming.
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                headers = dict(resp.headers)
                ctype = next(
                    (v for k, v in headers.items() if k.lower() == "content-type"), ""
                )
                # A server that ignores `stream` answers with plain JSON: read it as before.
                if (
                    body.get("stream")
                    and resp.status == 200
                    and "text/event-stream" in ctype.lower()  # media types ignore case
                ):
                    status, text = read_stream(resp)
                    return status, headers, text
                return (
                    resp.status,
                    headers,
                    resp.read().decode("utf-8", "replace"),
                )
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers or {}), e.read().decode("utf-8", "replace")

    def _origin(self) -> str:
        """scheme://host of the gateway: its spend API lives outside the /openai base."""
        parts = urllib.parse.urlsplit(self._root())
        return f"{parts.scheme}://{parts.netloc}"

    def _http_get(self, path: str) -> tuple[int, str]:
        url = self._origin() + path if path == BUDGET_PATH else self._root() + path
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "User-Agent": self.identity.user_agent,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")

    # ---- preflight: zero-token checks ------------------------------------
    def _diagnose(self, path: str, status: int, text: str) -> None:
        """Record what answered an unexpected preflight status, so a CI failure
        explains itself: the gateway's JSON error, or an HTML page from an edge
        (e.g. Cloudflare) in front of it. Never the key or the base URL; any
        key-shaped token in the body is redacted."""
        if status in (200, 401):
            return
        low = text.lower()
        if "error code: 1010" in low or "error 1010" in low:
            who = "Cloudflare error 1010 (request signature / User-Agent banned at the edge)"
        elif "cloudflare" in low or "cf-ray" in low:
            who = "a Cloudflare page (edge block, not the gateway)"
        elif "<html" in low:
            who = "an HTML page (an edge or proxy, not the gateway)"
        else:
            who = "the gateway's JSON"
        snippet = redact(text)[:160]
        self.diagnostics.append(
            f"preflight {path}: HTTP {status} from {who}: {snippet}"
        )

    def preflight(self, min_budget_usd: float) -> str | None:
        """None when the run may start; otherwise the reason it must not.

        Uses only the gateway's metadata endpoints — no completion, no tokens.
        A check the gateway cannot answer (route missing, no permission) is
        skipped rather than failed: preflight exists to avoid wasted requests,
        not to add a new way for a review to break.

        Only a 401 means the key itself is bad. A 403 on a METADATA route means
        this key may not call that route (keys can be scoped to the
        completion routes) — observed on the first live run, with a key that
        does serve completions. That check is skipped; if completions are
        forbidden too, the first real call fails fast with the gateway's text."""
        try:
            status, text = self._meta("/v1/models")
        except (LLMError, TimeoutError, urllib.error.URLError, OSError) as e:
            return f"gateway unreachable: {redact(str(e))}"
        self._diagnose("/v1/models", status, text)
        if status == 401:
            # Redacted: this reason is published in the pull request's summary,
            # and a gateway or proxy can echo the submitted key in a 401 body.
            return f"the gateway key was rejected (HTTP 401: {redact(text)[:160]})"
        if status == 200:
            try:
                ids = {m.get("id") for m in json.loads(text).get("data", [])}
            except (ValueError, AttributeError):
                ids = set()
            if ids and self.model not in ids:
                return f"model {self.model!r} is not available to this key"
        try:
            status, text = self._meta(BUDGET_PATH)
        except (TimeoutError, urllib.error.URLError, OSError):
            return None
        self._diagnose(BUDGET_PATH, status, text)
        if status == 200:
            try:
                left = _least_remaining(json.loads(text))
            except ValueError:
                return None
            if left is not None and left / NANO_USD < min_budget_usd:
                return f"the gateway key has ${left / NANO_USD:.2f} of budget left (needs ${min_budget_usd:.2f})"
        return None

    # ---- breaker -------------------------------------------------------
    def _record(self, ok: bool, *, streak: bool = True) -> None:
        """Book a request's outcome. `streak=False` counts a failure without
        advancing the run-wide breaker: for a failure that is about one prompt's
        content, which says nothing about whether the next bundle's call works."""
        with self._breaker_lock:
            if ok:
                self._fail_streak = 0
            elif streak:
                self._fail_streak += 1
            if not ok:
                self.ledger.failed_requests += 1

    def _trip(self) -> None:
        with self._breaker_lock:
            self._fail_streak = max(self._fail_streak, self.max_consecutive_failures)

    def _breaker_open(self) -> bool:
        with self._breaker_lock:
            return self._fail_streak >= self.max_consecutive_failures

    # ---- the call ------------------------------------------------------
    def complete(
        self,
        stage: str,
        messages: list[dict[str, Any]],
        *,
        max_tokens: int,
        tools: list[dict[str, Any]] | None = None,
        response_format: dict[str, Any] | None = None,
        temperature: float
        | None = None,  # omitted: reasoning models reject non-default values
        tool_choice: Any = "auto",
        cache_key: str | None = None,
        reasoning_effort: str | None = None,
    ) -> Completion:
        """`reasoning_effort` lowers this one call's effort (`effective_effort`);
        None keeps the client's."""
        if self._breaker_open():
            raise LLMError(
                f"{stage}: not sent — the run was stopped after {self.ledger.failed_requests} failed request(s)"
                + (f" ({self.stop_reason})" if self.stop_reason else "")
            )
        worst = self.worst_case_cost(messages, tools, max_tokens)
        if not self.ledger.reserve(worst):
            raise BudgetExhausted(
                f"{stage}: worst case ${worst:.4f} exceeds the ${self.ledger.remaining:.4f} left of the ${self.ledger.cap_usd:.2f} cap"
            )
        # What this call holds against the cap right now: a retry after an attempt
        # that may have been billed settles the old hold and takes a new one.
        hold = [worst]
        try:
            return self._complete(
                stage,
                messages,
                max_tokens,
                tools,
                response_format,
                temperature,
                tool_choice,
                cache_key,
                hold=hold,
                reasoning_effort=reasoning_effort,
            )
        finally:
            self.ledger.release(hold[0])

    def _body(
        self,
        messages: list[dict[str, Any]],
        max_tokens: int,
        tools: list[dict[str, Any]] | None,
        response_format: dict[str, Any] | None,
        temperature: float | None,
        tool_choice: Any,
        cache_key: str | None,
        effort: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
        }
        if temperature is not None and "temperature" not in self.unsupported:
            body["temperature"] = temperature
        if tools:
            body["tools"] = tools
            body["tool_choice"] = (
                "auto"
                if tool_choice == "required" and not self.required_tool_choice_ok
                else tool_choice
            )
        if response_format:
            body["response_format"] = response_format
        if effort and "reasoning_effort" not in self.unsupported:
            body["reasoning_effort"] = effort
        if cache_key and self.send_cache_key:
            # Routes requests sharing a prefix to the same cache (OpenAI `prompt_cache_key`).
            body["prompt_cache_key"] = cache_key
        return body

    def _learn_rejection(self, body: dict[str, Any], text: str) -> bool:
        """A 400 naming a parameter we can live without: stop sending it. True if learnt."""
        low = text.lower()
        # A rejected effort LEVEL steps down one level (max -> xhigh -> high -> ...)
        # instead of dropping reasoning altogether — losing reasoning is the worst
        # outcome for review quality, so it is the last resort, not the first.
        effort = (body.get("reasoning") or EMPTY).get("effort") or body.get(
            "reasoning_effort"
        )
        # Only when the error names the LEVEL (e.g. "'max' is not supported"); an
        # error about the parameter itself falls through and drops it below.
        names_level = (
            bool(effort)
            and re.search(rf"\b{re.escape(str(effort))}\b", low) is not None
        )
        if effort and names_level and effort in self.EFFORT_LADDER[:-1]:
            lower = self.EFFORT_LADDER[self.EFFORT_LADDER.index(effort) + 1]
            # A refused per-call override (`complete(reasoning_effort=...)`) steps
            # down this request only: the run's own level was not the one refused.
            if effort == self.reasoning_effort:
                self.reasoning_effort = lower
            if "reasoning" in body:
                body["reasoning"] = {"effort": lower}
            else:
                body["reasoning_effort"] = lower
            return True
        if (
            "reasoning" in body
            and "reasoning" in low
            and "reasoning_effort" not in body
        ):
            self.unsupported.update({"reasoning", "include"})
            body.pop("reasoning")
            body.pop("include", None)
            return True
        if "include" in body and "include" in low:
            self.unsupported.add("include")
            body.pop("include")
            return True
        # Matched as a word: "upstream" in a provider error must not turn streaming off.
        if body.get("stream") and _STREAM_PARAM.search(low):
            self.unsupported.add("stream")
            body.pop("stream")
            return True
        for p in self.DROPPABLE:
            if p in body and p in low:
                self.unsupported.add(p)
                body.pop(p)
                return True
        # Model Gateway hides the provider's message behind `provider_rejected`, so a
        # refused forced choice does not name `tool_choice`: downgrade once on that too.
        # A second refusal, with `auto`, is then fatal as before.
        if body.get("tool_choice") == "required" and (
            "tool_choice" in low or "provider_rejected" in low
        ):
            self.required_tool_choice_ok = False
            body["tool_choice"] = "auto"
            return True
        return False

    def _retry_after(self, headers: dict[str, str], attempt: int) -> float:
        for k, v in headers.items():
            if k.lower() == "retry-after":
                try:
                    return min(max(float(v), 0.0), self.max_retry_after_s)
                except ValueError:
                    break
        return float(2 ** (attempt + 1))

    # ---- Responses API ---------------------------------------------------
    @staticmethod
    def _to_input(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Chat-shaped messages as Responses `input` items. An assistant turn the
        Responses API produced carries its raw output items (`_items`) — including
        the encrypted reasoning — and those are replayed verbatim, so the model's
        reasoning survives across tool turns instead of restarting each turn."""
        out: list[dict[str, Any]] = []
        for m in messages:
            role = m.get("role")
            if role == "tool":
                out.append(
                    {
                        "type": "function_call_output",
                        "call_id": m.get("tool_call_id") or "",
                        "output": m.get("content") or "",
                    }
                )
            elif role == "assistant" and m.get("_items"):
                out.extend(m["_items"])
            elif role == "assistant":
                if m.get("content"):
                    out.append({"role": "assistant", "content": m["content"]})
                tool_calls: list[dict[str, Any]] = m.get("tool_calls") or []
                for tc in tool_calls:
                    fn = tc.get("function") or EMPTY
                    out.append(
                        {
                            "type": "function_call",
                            "call_id": tc.get("id") or "",
                            "name": fn.get("name") or "",
                            "arguments": fn.get("arguments") or "{}",
                        }
                    )
            else:
                out.append({"role": role or "user", "content": m.get("content") or ""})
        return out

    def _responses_body(
        self,
        messages: list[dict[str, Any]],
        max_tokens: int,
        tools: list[dict[str, Any]] | None,
        temperature: float | None,
        tool_choice: Any,
        cache_key: str | None,
        effort: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "input": self._to_input(messages),
            "max_output_tokens": max_tokens,
            "store": False,  # stateless: nothing kept server-side; reasoning rides back encrypted
        }
        if "stream" not in self.unsupported:
            # Model Gateway cuts a non-streaming call at 90 s; a stream is kept alive.
            body["stream"] = True
        if tools:
            body["tools"] = [{"type": "function", **t["function"]} for t in tools]
            body["tool_choice"] = (
                "auto"
                if tool_choice == "required" and not self.required_tool_choice_ok
                else tool_choice
            )
        if effort and "reasoning" not in self.unsupported:
            body["reasoning"] = {"effort": effort}
            if "include" not in self.unsupported:
                body["include"] = ["reasoning.encrypted_content"]
        if temperature is not None and "temperature" not in self.unsupported:
            body["temperature"] = temperature
        if cache_key and self.send_cache_key:
            body["prompt_cache_key"] = cache_key
        return body

    @staticmethod
    def _parse_responses(
        data: dict[str, Any],
    ) -> tuple[str, list[dict[str, Any]], dict[str, Any], dict[str, Any], str]:
        items: list[dict[str, Any]] = data.get("output") or []
        text_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        for it in items:
            if it.get("type") == "message":
                content_parts: list[dict[str, Any]] = it.get("content") or []
                for c in content_parts:
                    if c.get("type") in ("output_text", "text"):
                        text_parts.append(c.get("text") or "")
            elif it.get("type") == "function_call":
                tool_calls.append(
                    {
                        "id": it.get("call_id") or it.get("id") or "",
                        "type": "function",
                        "function": {
                            "name": it.get("name") or "",
                            "arguments": it.get("arguments") or "{}",
                        },
                    }
                )
        u = data.get("usage") or EMPTY
        usage: dict[str, Any] = {
            "prompt_tokens": u.get("input_tokens", 0),
            "completion_tokens": u.get("output_tokens", 0),
            "prompt_tokens_details": {
                "cached_tokens": (u.get("input_tokens_details") or EMPTY).get(
                    "cached_tokens", 0
                )
            },
            "reasoning_tokens": (u.get("output_tokens_details") or EMPTY).get(
                "reasoning_tokens", 0
            ),
        }
        content = "".join(text_parts)
        message: dict[str, Any] = {
            "role": "assistant",
            "content": content,
            "tool_calls": tool_calls,
            "_items": items,
        }
        return content, tool_calls, usage, message, str(data.get("status") or "")

    def _note_call(self, **event: Any) -> None:
        with self._calls_lock:
            event["n"] = len(self.calls) + 1
            self.calls.append(event)
        if self.log:
            try:
                self.log(event)
            except Exception:  # noqa: BLE001 - a logging sink must never break a review
                print(
                    f"{self.identity.name}: (a call-log line could not be written)",
                    file=sys.stderr,
                )

    def _complete(
        self,
        stage: str,
        messages: list[dict[str, Any]],
        max_tokens: int,
        tools: list[dict[str, Any]] | None,
        response_format: dict[str, Any] | None,
        temperature: float | None,
        tool_choice: Any,
        cache_key: str | None,
        *,
        hold: list[float] | None = None,
        reasoning_effort: str | None = None,
    ) -> Completion:
        # The reservation `complete` took for this call; None when called directly.
        worst = hold[0] if hold else 0.0

        def build() -> dict[str, Any]:
            effort = self.effective_effort(reasoning_effort)
            if self.api == "responses":
                return self._responses_body(
                    messages,
                    max_tokens,
                    tools,
                    temperature,
                    tool_choice,
                    cache_key,
                    effort,
                )
            return self._body(
                [{k: v for k, v in m.items() if k != "_items"} for m in messages],
                max_tokens,
                tools,
                response_format,
                temperature,
                tool_choice,
                cache_key,
                effort,
            )

        body = build()
        last = ""
        attempt = 0
        learnt = 0
        while True:
            t0 = time.monotonic()
            try:
                status, headers, text = self._transport(body)
            # http.client.HTTPException covers IncompleteRead: a stream (or body) cut
            # mid-chunk raises it, not OSError, and it is transport weather like a timeout.
            except (
                TimeoutError,
                urllib.error.URLError,
                OSError,
                http.client.HTTPException,
            ) as e:
                status, headers, text = 0, {}, f"transport: {e}"
            latency_ms = int((time.monotonic() - t0) * 1000)
            if status == 200:
                # Parsed before anything is booked: a 200 whose body is not a
                # completion (truncated, not JSON, the wrong shape) may still have
                # been generated and billed, so it takes the failed-attempt path
                # below as a cut stream does: its hold is settled, never released.
                try:
                    # Not narrowed by isinstance: a body that is not an object
                    # (a list, a string, null) fails on `.get` below instead.
                    data = json.loads(text)
                    choice: dict[str, Any]
                    msg: dict[str, Any]
                    usage: dict[str, Any]
                    if self.api == "responses":
                        _, _, usage, msg, finish = self._parse_responses(data)
                        choice = {"message": msg, "finish_reason": finish}
                    else:
                        choice = (data.get("choices") or [{}])[0]
                        msg = choice.get("message") or {}
                        usage = data.get("usage") or {}
                    if not all(isinstance(x, dict) for x in (msg, usage)):
                        raise TypeError("not a completion")
                    reported = None
                    for k, v in headers.items():
                        if k.lower() == PRICE_HEADER:
                            reported = gateway_cost(v, usage)
                    cost = self.actual_cost(usage, reported)
                except (
                    ValueError,
                    TypeError,
                    AttributeError,
                    KeyError,
                    IndexError,
                ) as e:
                    status, text = (
                        0,
                        f"malformed HTTP 200 response ({type(e).__name__})",
                    )
                else:
                    self._record(True)
                    self.ledger.book(stage, cost, usage)
                    self._note_call(
                        stage=stage,
                        api=self.api,
                        status=200,
                        attempt=attempt,
                        latency_ms=latency_ms,
                        input=int(usage.get("prompt_tokens") or 0),
                        cached=int(
                            (usage.get("prompt_tokens_details") or EMPTY).get(
                                "cached_tokens"
                            )
                            or 0
                        ),
                        output=int(usage.get("completion_tokens") or 0),
                        reasoning=int(usage.get("reasoning_tokens") or 0),
                        cost=round(cost, 6),
                        tool_calls=len(msg.get("tool_calls") or []),
                        # What this request was sent with: an override and a
                        # refused level both show here, not the client's level.
                        effort=_sent_effort(body),
                    )
                    return Completion(
                        content=msg.get("content") or "",
                        tool_calls=msg.get("tool_calls") or [],
                        usage=usage,
                        cost=cost,
                        finish_reason=choice.get("finish_reason") or "",
                        message=msg,
                    )
            # A content refusal is bundle-local: it is a failed request, but it must not
            # open the breaker on bundles whose prompts were never refused. Each bundle
            # stops at its first refusal, so this costs at most one request per bundle.
            refused = status == 400 and _error_reason(text) == PROVIDER_REJECTED
            self._record(False, streak=not refused)
            error = redact(text)
            last = f"HTTP {status}: {error}"
            # The size of what was sent, so a refused or oversized request can be
            # told apart from a bad one without recording the prompt itself.
            request_chars = len(json.dumps(body))
            input_tokens_est = estimate_tokens(
                json.dumps(prompt_view(messages)) + (json.dumps(tools) if tools else "")
            )
            self._note_call(
                stage=stage,
                api=self.api,
                status=status,
                attempt=attempt,
                latency_ms=latency_ms,
                request_chars=request_chars,
                input_tokens_est=input_tokens_est,
                error=error,
            )
            if self.api == "responses" and status in (404, 405, 501):
                # The gateway has no /v1/responses: switch once, for the whole run, to chat —
                # where luna can call tools only without reasoning — and say so.
                self.api = "chat"
                self.fell_back = f"/v1/responses unavailable (HTTP {status}); used chat completions with reasoning off"
                self.reasoning_effort = "none"
                with self._breaker_lock:
                    self._fail_streak = max(
                        self._fail_streak - 1, 0
                    )  # a routing miss, not an outage
                body = build()
                continue
            if status in (400, 429) and _is_budget_error(text):
                raise BudgetExhausted(f"{stage}: gateway budget exhausted ({last})")
            if (
                status == 400
                and learnt < len(self.DROPPABLE) + 1
                and self._learn_rejection(body, text)
            ):
                learnt += 1
                continue  # a rejected optional parameter is not transport weather: no attempt consumed
            if status == 400 and _error_reason(text) == PROVIDER_REJECTED:
                # The provider refused this prompt's content. Retrying the same prompt is
                # refused again, so never retry; but it says nothing about the other
                # bundles' prompts, so the breaker is neither tripped nor advanced.
                raise ContentRejected(
                    f"{stage}: {last} — the model provider refused this request's content; "
                    "the same content is refused again on retry",
                    stage=stage,
                    error=error,
                    request_chars=request_chars,
                    input_tokens_est=input_tokens_est,
                )
            if status in self.FATAL:
                # Our side is wrong (key, alias, request shape, context size). Every other
                # bundle would send the same thing and fail the same way: open the breaker
                # for the whole run and stop now, without a single retry.
                self.stop_reason = f"{stage}: HTTP {status}"
                self._trip()
                raise FatalRequestError(
                    f"{stage}: {last} — stopping the run (a request {self.identity.name} got wrong; retrying cannot help)"
                )
            retryable = status == 0 or status == 429 or status >= 500
            # A cut stream, a timeout or a 5xx can come after the provider has
            # generated tokens, and those are billed, but no usage comes back to
            # book. So the attempt's worst case is booked as spent, and a retry
            # must reserve its own: one reservation never covers two billable
            # attempts. The ledger may overstate a failed call, never understate it.
            billable = status == 0 or status >= 500
            if billable and hold is not None and hold[0]:
                self.ledger.settle(stage, hold[0])
                hold[0] = 0.0
            if not retryable or attempt >= self.max_retries or self._breaker_open():
                break
            if billable and hold is not None:
                if not self.ledger.reserve(worst):
                    raise BudgetExhausted(
                        f"{stage}: not retried — the failed attempt may have been billed, and "
                        f"a retry's worst case ${worst:.4f} exceeds the ${self.ledger.remaining:.4f} left "
                        f"of the ${self.ledger.cap_usd:.2f} cap ({last})"
                    )
                hold[0] = worst
            time.sleep(self._retry_after(headers, attempt))
            attempt += 1
        raise LLMError(f"{stage}: {last}")
