"""Call a model with a YAML spec plus free text, and return the reply.

Groq serves openai/gpt-oss-120b on its free tier. Gemini is available by
explicitly selecting a Gemini model. Calling OpenRouter is a separate switch
from allowing a paid model. Free mode sends a model only when that provider is
confirmed to serve it for free.
"""

import os
import re
import time
from pathlib import Path

import yaml

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
CEREBRAS_BASE_URL = "https://api.cerebras.ai/v1"
CEREBRAS_MODEL = "gpt-oss-120b"  # Cerebras's id for the same open-weight model Groq serves as openai/gpt-oss-120b
GROQ_MODEL = "openai/gpt-oss-120b"
GEMINI_FREE_MODEL = "gemini-3.8-flash"
DEFAULT_MODEL = GROQ_MODEL
FREE_MODEL = "openrouter/free"  # $0 router; picks an available free model
# Tried in order by OpenRouter if an explicit paid model is rate-limited or down.
# route_models() omits them for a free request. The Groq fallback does not use them.
FALLBACK_MODELS = [
    "openai/gpt-5.6-terra",  # $2 / $12
    "deepseek/deepseek-v4-pro-0813",  # $0.58 / $1.73
]
_FALLBACK_ERRORS = {"APIConnectionError", "APITimeoutError", "RateLimitError", "InternalServerError"}
_FALLBACK_STATUS = {401, 403, 404, 408, 409, 429, 500, 502, 503, 529}


def is_free_model(model: str) -> bool:
    """True for an OpenRouter id that the provider marks as free."""
    return model == FREE_MODEL or model.endswith(":free")


def confirmed_free(provider: str, model: str) -> bool:
    """True only for a provider and model id already known to be free.

    openai/gpt-oss-120b is free on Groq. The same id on OpenRouter is billed,
    so it is not confirmed free there.
    """
    if provider == "groq" and model == GROQ_MODEL:
        return True
    if provider == "gemini" and model == GEMINI_FREE_MODEL:
        return True
    if provider == "cerebras" and model == CEREBRAS_MODEL:
        return True  # free-trial credits only; nothing here buys more (ALLOW_PAID stays false)
    return provider == "openrouter" and is_free_model(model)


def _route_allowed(provider: str, model: str) -> bool:
    return confirmed_free(provider, model) or ALLOW_PAID


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


# Safety defaults (Private Alpha preflight, intentional behaviour change): every fallback is explicit opt-in.
# OpenRouter fallback is OFF unless FACTTHREAD_OPENROUTER_FALLBACK is set true (it used to default on).
# Paid fallback models stay off until a caller sets FACTTHREAD_ALLOW_PAID.
ALLOW_OPENROUTER_FALLBACK = _env_flag("FACTTHREAD_OPENROUTER_FALLBACK", False)
ALLOW_PAID = _env_flag("FACTTHREAD_ALLOW_PAID", False)


def configure_providers(*, allow_openrouter_fallback: bool | None = None, allow_paid: bool | None = None) -> None:
    """Set the provider switches for this process. Paid fallback stays off unless allow_paid is true."""
    global ALLOW_OPENROUTER_FALLBACK, ALLOW_PAID
    if allow_openrouter_fallback is not None:
        ALLOW_OPENROUTER_FALLBACK = allow_openrouter_fallback
    if allow_paid is not None:
        ALLOW_PAID = allow_paid


def selected_provider() -> str:
    """Primary provider for GROQ_MODEL requests: FACTTHREAD_PROVIDER = groq (default) | cerebras."""
    raw = (os.environ.get("FACTTHREAD_PROVIDER") or "groq").strip().lower()
    if raw not in {"groq", "cerebras"}:
        raise RuntimeError(f"FACTTHREAD_PROVIDER must be groq or cerebras, not {raw!r}.")
    return raw


def route_models(model: str) -> list[str]:
    """OpenRouter model ids for one request.

    Free mode returns a confirmed-free id and nothing else. An unconfirmed id
    is omitted rather than sent as the primary model. Paid fallback ids are
    added only when paid models are allowed.
    """
    if not _route_allowed("openrouter", model):
        return []
    if not ALLOW_PAID:
        return [model]
    extras = [item for item in FALLBACK_MODELS if item != model]
    return [model, *extras]


def provider_chain(model: str) -> list[dict]:
    """Providers allowed for this model. OpenRouter and paid models are separate switches."""
    if model.startswith("gemini-"):
        if not _route_allowed("gemini", model):
            return []
        return [
            {
                "provider": "gemini",
                "model": model,
                "base_url": GEMINI_BASE_URL,
                "key_name": "GEMINI_API_KEY",
                "models": [model],
                "route_reason": "gemini_requested",
            }
        ]
    if model == GROQ_MODEL:
        chain = []
        if selected_provider() == "cerebras":
            if _route_allowed("cerebras", CEREBRAS_MODEL):
                chain.append(
                    {
                        "provider": "cerebras",
                        "model": CEREBRAS_MODEL,
                        "base_url": CEREBRAS_BASE_URL,
                        "key_name": "CEREBRAS_API_KEY",
                        "models": [CEREBRAS_MODEL],
                        "route_reason": "cerebras_primary",
                    }
                )
        elif _route_allowed("groq", model):
            chain.append(
                {
                    "provider": "groq",
                    "model": GROQ_MODEL,
                    "base_url": GROQ_BASE_URL,
                    "key_name": "GROQ_API_KEY",
                    "models": [GROQ_MODEL],
                    "route_reason": "groq_primary",
                }
            )
        if ALLOW_OPENROUTER_FALLBACK and _route_allowed("openrouter", model):
            chain.append(
                {
                    "provider": "openrouter",
                    "model": GROQ_MODEL,
                    "base_url": OPENROUTER_BASE_URL,
                    "key_name": "OPENROUTER_API_KEY",
                    "models": [GROQ_MODEL],
                    "route_reason": "openrouter_same_model",
                }
            )
        return chain
    if not ALLOW_OPENROUTER_FALLBACK:
        return []
    models = route_models(model)
    if not models:
        return []
    return [
        {
            "provider": "openrouter",
            "model": models[0],
            "base_url": OPENROUTER_BASE_URL,
            "key_name": "OPENROUTER_API_KEY",
            "models": models,
            "route_reason": "openrouter_requested",
        }
    ]


# Teammates: replace "xxx" with your own OpenRouter key (starts with sk-or-).
# While it is still "xxx", the key is read from the environment, repo .env, or ~/.hermes/.env.
# Never commit a real key.
OPENROUTER_API_KEY = "xxx"


def _env_paths() -> list[Path]:
    root = Path(__file__).resolve().parents[1]
    return [Path.cwd() / ".env", root / ".env", Path.home() / ".hermes" / ".env"]


def _read_key_from_env_file(path: Path, name: str) -> tuple[str, str]:
    """Return (key, status) where status is missing|empty|ok."""
    if not path.is_file():
        return "", "missing"
    found_blank = False
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("export "):
            s = s[7:].strip()
        found, _, value = s.partition("=")
        if found.strip() != name:
            continue
        key = value.strip().strip("\"'")
        if key and key != "xxx":
            return key, "ok"
        found_blank = True
    return "", "empty" if found_blank else "missing"


def lookup_key(name: str) -> tuple[str, str]:
    """Return (key, ok|empty|missing). Does not print the key."""
    if name == "OPENROUTER_API_KEY" and OPENROUTER_API_KEY and OPENROUTER_API_KEY != "xxx":
        return OPENROUTER_API_KEY, "ok"
    key = (os.environ.get(name) or "").strip()
    if key and key != "xxx":
        return key, "ok"
    saw_empty = False
    for path in _env_paths():
        key, status = _read_key_from_env_file(path, name)
        if status == "ok":
            return key, "ok"
        if status == "empty":
            saw_empty = True
    return "", "empty" if saw_empty else "missing"


def _load_api_key() -> str:
    """OpenRouter key: constant above, then process env, then local .env files."""
    key, status = lookup_key("OPENROUTER_API_KEY")
    if status == "ok":
        return key
    if status == "empty":
        raise RuntimeError(
            "Found .env but OPENROUTER_API_KEY is empty. Open .env in the project root "
            "and paste your key right after the equals sign, then restart the server."
        )
    raise RuntimeError(
        "OPENROUTER_API_KEY is not set. Paste it into the gitignored .env next to README "
        "(OPENROUTER_API_KEY=sk-or-...) or export it in the same terminal as the server."
    )


def require_provider_key(model: str = DEFAULT_MODEL) -> None:
    """Raise when every provider for this model is missing a key. Does not call a model."""
    missing: list[str] = []
    for target in provider_chain(model):
        _, status = lookup_key(target["key_name"])
        if status == "ok":
            return
        missing.append(f"{target['key_name']} is {status}")
    raise RuntimeError(
        "No model key is configured (" + "; ".join(missing) + "). "
        "Set the API key for the selected provider (GROQ_API_KEY, CEREBRAS_API_KEY, GEMINI_API_KEY, or OPENROUTER_API_KEY)."
    )


def ask_llm(
    yaml_spec: str | dict,
    text: str,
    model: str = DEFAULT_MODEL,
    temperature: float = 0.0,
    response_format: dict | None = None,
) -> str:
    """Send `yaml_spec` (instructions/schema) and `text` (user input) to the model.

    `yaml_spec` may be a YAML string or a dict (dumped to YAML). It goes in the
    system message; `text` goes in the user message. Returns the model's reply.
    """
    if isinstance(yaml_spec, dict):
        yaml_spec = yaml.safe_dump(yaml_spec, sort_keys=False, allow_unicode=True)
    else:
        yaml.safe_load(yaml_spec)  # fail early on malformed YAML

    response, _target = _complete(
        _messages(yaml_spec, text), model=model, temperature=temperature,
        include_usage=False, response_format=response_format,
    )
    return _message_text(response)


def _usage_dict(usage: object) -> dict:
    if usage is None:
        return {}
    data = usage.model_dump() if hasattr(usage, "model_dump") else {}
    extra = getattr(usage, "model_extra", None) or {}
    if isinstance(extra, dict):
        data = {**extra, **data}
    for name in ("prompt_tokens", "completion_tokens", "total_tokens", "cost"):
        value = getattr(usage, name, None)
        if data.get(name) is None and value is not None:
            data[name] = value
    return data


def ask_llm_usage(
    yaml_spec: str | dict,
    text: str,
    model: str = DEFAULT_MODEL,
    temperature: float = 0.0,
    response_format: dict | None = None,
    max_completion_tokens: int | None = None,
    include_reasoning: bool = False,
    reasoning_effort: str | None = None,
) -> dict:
    """Same call as ask_llm, plus the served model, token usage, cost, and elapsed seconds.

    ``content_source`` says where ``content`` came from: ``content`` (the answer), ``reasoning`` (the answer was empty
    and the reasoning text was substituted, the existing fallback) or ``empty``. ``include_reasoning`` adds the raw
    reasoning text (``reasoning_text``) for callers that store private diagnostics; it changes nothing that is sent.
    ``reasoning_effort`` is sent only when given (None: the parameter is omitted and the provider default applies).

    cost_usd is "unknown" when the provider does not report a cost. It is not estimated and it is not recorded as zero.
    """
    if isinstance(yaml_spec, dict):
        yaml_spec = yaml.safe_dump(yaml_spec, sort_keys=False, allow_unicode=True)
    else:
        yaml.safe_load(yaml_spec)

    max_completion_tokens = _effective_max_completion(max_completion_tokens)
    started = time.perf_counter()
    response, target = _complete(
        _messages(yaml_spec, text), model=model, temperature=temperature,
        include_usage=True, response_format=response_format,
        max_completion_tokens=max_completion_tokens, reasoning_effort=reasoning_effort,
    )
    elapsed = time.perf_counter() - started
    usage_data = _usage_dict(getattr(response, "usage", None))
    cost = usage_data.get("cost")
    reported = isinstance(cost, int | float)
    served = getattr(response, "model", None) or target["model"]
    attempts = target.get("attempts") or []
    if attempts:
        attempts[-1]["cost_usd"] = cost if reported else "unknown"
        attempts[-1]["served_model"] = served
    message = response.choices[0].message
    answer = message.content or ""
    content = _message_text(response)
    content_source = "content" if answer.strip() else ("reasoning" if content else "empty")
    extra_fields: dict = {}
    if include_reasoning:
        message_extra = getattr(message, "model_extra", None) or {}
        extra_fields["reasoning_text"] = getattr(message, "reasoning", None) or (
            message_extra.get("reasoning") if isinstance(message_extra, dict) else None)
    return {
        "content": content,
        "content_source": content_source,
        **extra_fields,
        "model": served,
        "requested_model": target["model"],
        "provider": target["provider"],
        "route_reason": target.get("route_reason"),
        "http_status": target.get("http_status"),
        "cache_hit": False,
        "usage": usage_data,
        "rate_limit_headers": target.get("rate_limit_headers") or {},
        "finish_reason": getattr(response.choices[0], "finish_reason", None),
        "max_completion_tokens": max_completion_tokens,
        "reasoning_effort": reasoning_effort,   # what was sent (None: omitted, provider default)
        "cost_usd": cost if reported else "unknown",
        "elapsed_s": elapsed,
        "attempts": attempts,
    }


def _messages(yaml_spec: str, text: str) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": "Follow the YAML specification below when answering.\n\n" + yaml_spec},
        {"role": "user", "content": text},
    ]


def _message_text(response: object) -> str:
    message = response.choices[0].message
    content = message.content or ""
    if content.strip():
        return content
    extra = getattr(message, "model_extra", None) or {}
    return getattr(message, "reasoning", None) or (extra.get("reasoning") if isinstance(extra, dict) else "") or ""


def _client(target: dict, timeout: float | None = None):
    from openai import OpenAI

    # Retry policy is owned by the caller so rate limits and transient errors are recorded once.
    options = {"api_key": target["api_key"], "base_url": target["base_url"], "max_retries": 0}
    if timeout is not None:  # only the scheduler path (FACTTHREAD_SCHEDULER) passes a timeout
        options["timeout"] = timeout
    return OpenAI(**options)


class RateLimited(RuntimeError):
    """The provider refused the request. retry_after is seconds, when the server gave one."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after
        self.status_code = 429


def is_rate_limit(exc: BaseException) -> bool:
    if isinstance(exc, RateLimited):
        return True
    if getattr(exc, "status_code", None) == 429 or type(exc).__name__ == "RateLimitError":
        return True
    text = str(exc).lower()
    return "429" in text or "rate limit" in text


def retry_after_seconds(exc: BaseException) -> float | None:
    """Read Retry-After from the error. A missing header stays missing."""
    direct = getattr(exc, "retry_after", None)
    if isinstance(direct, int | float):
        return float(direct)
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    raw = headers.get("retry-after") if headers is not None and hasattr(headers, "get") else None
    if isinstance(raw, int | float):
        return float(raw)
    if isinstance(raw, str) and raw.strip().replace(".", "", 1).isdigit():
        return float(raw.strip())
    message = str(exc)
    minutes = re.search(r"(\d+)m(\d+(?:\.\d+)?)s", message)
    if minutes and is_rate_limit(exc):
        return int(minutes.group(1)) * 60 + float(minutes.group(2))
    seconds = re.search(r"(\d+(?:\.\d+)?)\s*s", message)
    if seconds and is_rate_limit(exc) and ("retry" in message.lower() or "try again" in message.lower()):
        return float(seconds.group(1))
    return None


def should_fallback(exc: BaseException) -> bool:
    status = getattr(exc, "status_code", None)
    return status in _FALLBACK_STATUS or type(exc).__name__ in _FALLBACK_ERRORS


def _no_route_message(model: str) -> str:
    if not ALLOW_PAID and not any(
        confirmed_free(provider, model)
        for provider in ("groq", "cerebras", "gemini", "openrouter")
    ):
        return (
            f"{model} is not a confirmed free model. Paid models are not allowed, so it was not called. "
            "The fixed_rules baseline was not substituted."
        )
    if not ALLOW_OPENROUTER_FALLBACK and model != GROQ_MODEL and not model.startswith("gemini-"):
        return (
            f"OpenRouter is not allowed, so {model} was not called. "
            "The fixed_rules baseline was not substituted."
        )
    if ALLOW_OPENROUTER_FALLBACK and not ALLOW_PAID and model == GROQ_MODEL:
        return (
            "OpenRouter was not called because openai/gpt-oss-120b is not a confirmed free model there. "
            "Paid models are not allowed. The fixed_rules baseline was not substituted."
        )
    return f"No provider is allowed for {model}. The fixed_rules baseline was not substituted."


def available_targets(model: str) -> list[dict]:
    """Providers that have a key and are allowed for this model. Raises when none are."""
    chain = provider_chain(model)
    if not chain:
        raise RuntimeError(_no_route_message(model))
    ready: list[dict] = []
    missing: list[str] = []
    for target in chain:
        key, status = lookup_key(target["key_name"])
        if status == "ok":
            ready.append({**target, "api_key": key})
        else:
            missing.append(f"{target['key_name']} is {status}")
    if not ready:
        raise RuntimeError(
            "No model key is configured (" + "; ".join(missing) + "). "
            "Set the API key for the selected provider (GROQ_API_KEY, CEREBRAS_API_KEY, GEMINI_API_KEY, or OPENROUTER_API_KEY)."
        )
    return ready


def _attempt(target: dict) -> dict:
    return {
        "route_reason": target.get("route_reason"),
        "provider": target["provider"],
        "model": target["model"],
        "cache_hit": False,
        "ok": False,
        "cost_usd": "unknown",
    }


def _redact_provider_value(value):
    """Keep provider diagnostics while removing credentials and organization IDs."""
    if isinstance(value, dict):
        return {
            key: _redact_provider_value(item)
            for key, item in value.items()
            if str(key).lower() not in {"api_key", "authorization", "headers"}
        }
    if isinstance(value, list):
        return [_redact_provider_value(item) for item in value]
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        value = re.sub(r"(?:gsk_|sk-)[A-Za-z0-9_-]+", "[REDACTED_KEY]", value)
        value = re.sub(r"AIza[0-9A-Za-z_-]{20,}", "[REDACTED_KEY]", value)
        value = re.sub(r"org_[A-Za-z0-9]+", "[REDACTED_ORG]", value)
        value = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._-]+", r"\1[REDACTED_KEY]", value)
    return value


def _provider_error_details(exc: BaseException) -> dict:
    body = getattr(exc, "body", None)
    response = getattr(exc, "response", None)
    if body is None and response is not None:
        body = getattr(response, "text", None)
        if body is None:
            content = getattr(response, "content", None)
            body = content if isinstance(content, bytes) else None
    safe_body = _redact_provider_value(body)
    error_object = body.get("error") if isinstance(body, dict) else None
    error_object = error_object if isinstance(error_object, dict) else {}
    request_parameters = getattr(exc, "factthread_request_parameters", None)
    return {
        "http_status": getattr(exc, "status_code", None),
        "exception_type": type(exc).__name__,
        "error_type": error_object.get("type") or getattr(exc, "type", None),
        "error_code": error_object.get("code") or getattr(exc, "code", None),
        "error_body": safe_body,
        "error_body_available": body is not None,
        "rate_limit_headers": _rate_limit_headers(getattr(response, "headers", None)),
        "request_parameters": _redact_provider_value(request_parameters),
    }


def _rate_limit_headers(headers: object) -> dict[str, str]:
    if headers is None or not hasattr(headers, "get"):
        return {}
    names = (
        "retry-after",
        "x-ratelimit-limit-requests",
        "x-ratelimit-limit-tokens",
        "x-ratelimit-remaining-requests",
        "x-ratelimit-remaining-tokens",
        "x-ratelimit-reset-requests",
        "x-ratelimit-reset-tokens",
    )
    return {name: str(headers.get(name)) for name in names if headers.get(name) is not None}


def _fail(message: str, exc: BaseException, attempts: list[dict]):
    if is_rate_limit(exc):
        error = RateLimited(message, retry_after=retry_after_seconds(exc))
    else:
        error = RuntimeError(message)
    error.attempts = attempts
    raise error from exc


# ---------------------------------------------------------------- offline mode and call scheduler (Sprint 1)
# FACTTHREAD_OFFLINE (default off): every model call is refused before a key is looked up; offline product flows
# inject dry-run adapters instead (web/offline_adapters.py).
# FACTTHREAD_SCHEDULER (default off): each provider attempt goes through one process-wide
# pipeline/scheduler.Scheduler per (provider, model): RPM/TPM/RPD/TPD buckets, FIFO, timeout, cancellation.
# A scheduler stop/park/budget/timeout/429 never falls through to another provider (no silent switch); other
# provider errors keep the existing fallback rules (OpenRouter and paid routes stay behind their own switches).
# With both flags off this module behaves exactly as before.
OFFLINE_ENV = "FACTTHREAD_OFFLINE"
SCHEDULER_ENV = "FACTTHREAD_SCHEDULER"
SCHEDULER_STATE_DIR_ENV = "FACTTHREAD_SCHED_STATE_DIR"
SCHEDULER_COMPLETION_ALLOWANCE = 2048  # tokens assumed for the reply when the caller sets no max_completion_tokens
DEFAULT_MAX_COMPLETION_ENV = "FACTTHREAD_DEFAULT_MAX_COMPLETION_TOKENS"   # unset (default): behaviour unchanged


def _effective_max_completion(value: int | None) -> int | None:
    """A caller's own ``max_completion_tokens`` wins. Otherwise ``FACTTHREAD_DEFAULT_MAX_COMPLETION_TOKENS`` (Private
    Alpha) both caps the provider's output AND is the scheduler's output reservation (input estimate + this cap), so
    the reservation is a real maximum instead of the 2,048-token allowance assumed for an uncapped reply."""
    if value is not None:
        return value
    raw = (os.environ.get(DEFAULT_MAX_COMPLETION_ENV) or "").strip()
    if not raw:
        return None
    try:
        parsed = int(raw)
    except ValueError:
        parsed = 0
    if parsed <= 0:
        raise RuntimeError(f"{DEFAULT_MAX_COMPLETION_ENV} must be a positive integer")
    return parsed
_SCHEDULERS: dict = {}
_POOLS: dict = {}  # (provider, key_name) -> SharedQuota: models behind one key are NOT assumed independent
_SCHEDULERS_LOCK = None


def _alpha_guard_errors() -> list[str]:
    import importlib
    import sys

    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    return importlib.import_module("alpha_guard").errors()


def _alpha_purpose_errors() -> list[str]:
    import importlib
    import sys

    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    return importlib.import_module("alpha_guard").purpose_errors(
        os.environ, _pipeline_module("cancellation").current_labels())


def _pipeline_module(name: str):
    import importlib
    import sys

    pipeline = str(Path(__file__).resolve().parents[1] / "pipeline")
    if pipeline not in sys.path:
        sys.path.insert(0, pipeline)
    return importlib.import_module(name)


def _flag(name: str) -> bool:
    """Same rule as pipeline/recovery._flag (on/1/true/yes, default off). Kept local so that with the flags off
    this module never imports from pipeline/ or touches sys.path."""
    return str(os.environ.get(name) or "off").strip().lower() in {"on", "1", "true", "yes"}


def offline_enabled() -> bool:
    return _flag(OFFLINE_ENV)


def scheduler_enabled() -> bool:
    return _flag(SCHEDULER_ENV)


def _provider_from_detail(detail: str | None) -> str | None:
    match = re.search(r"provider: ([\w:]+)", str(detail or ""))
    return match.group(1) if match else None


def shared_pool_for(provider: str, key_name: str | None = None):
    """The process-wide account-level quota for one provider + API key name (never the key value)."""
    scheduler = _pipeline_module("scheduler")
    key = (provider, key_name or provider)
    if key not in _POOLS:
        state_dir = (os.environ.get(SCHEDULER_STATE_DIR_ENV) or "").strip()
        name = re.sub(r"[^A-Za-z0-9._-]", "_", f"pool__{provider}__{key_name or provider}")
        state_path = Path(state_dir) / f"{name}.json" if state_dir else None
        pool = scheduler.SharedQuota(name, scheduler.shared_limits_for(provider), state_path=state_path)
        saved = scheduler.load_state(state_path) if state_path else None
        if saved:
            pool.restore(saved)
        _POOLS[key] = pool
    return _POOLS[key]


def scheduler_for(provider: str, model: str, key_name: str | None = None):
    """The process-wide scheduler for one provider/model (created on first use from FACTTHREAD_SCHED_*), attached to
    the shared account-level pool of its provider + key name."""
    global _SCHEDULERS_LOCK
    import dataclasses
    import threading

    scheduler = _pipeline_module("scheduler")
    if _SCHEDULERS_LOCK is None:
        _SCHEDULERS_LOCK = threading.Lock()
    with _SCHEDULERS_LOCK:
        key = (provider, model)
        if key not in _SCHEDULERS:
            limits = scheduler.limits_for(provider)
            pname = re.sub(r"[^A-Z0-9]", "_", provider.upper())
            if not (os.environ.get("FACTTHREAD_SCHED_ON_RATE_LIMIT") or os.environ.get(f"FACTTHREAD_SCHED_{pname}_ON_RATE_LIMIT")):
                limits = dataclasses.replace(limits, on_rate_limit="park")  # a server parks; experiments set stop
            if _flag("FACTTHREAD_ALPHA"):   # Private Alpha: a provider 5xx or timeout always stops (persisted); not configurable
                limits = dataclasses.replace(limits, on_server_error="stop")
            state_dir = (os.environ.get(SCHEDULER_STATE_DIR_ENV) or "").strip()
            state_path = None
            if state_dir:
                state_path = Path(state_dir) / (re.sub(r"[^A-Za-z0-9._-]", "_", f"{provider}__{model}") + ".json")
            sched = scheduler.Scheduler(provider, model, limits, lambda payload, timeout: payload(),
                                        state_path=state_path, shared=[shared_pool_for(provider, key_name)])
            saved = scheduler.load_state(state_path) if state_path else None
            if saved:
                sched.restore(saved)  # in-flight entries from a previous process become "unknown", never resent
            _SCHEDULERS[key] = sched
        return _SCHEDULERS[key]


class AlphaGuardError(RuntimeError):
    """The Private Alpha configuration does not allow a real model call (for example the scheduler is off)."""

    factthread_no_fallback = True


class RequestTooLarge(RuntimeError):
    """A single request's token estimate exceeds a scheduler token bucket's capacity (it could never be admitted)."""


def _scheduled_send(target: dict, send, estimate: int | None):
    """Run one provider attempt through the scheduler. Returns the provider result or raises."""
    import uuid

    scheduler = _pipeline_module("scheduler")
    cancellation = _pipeline_module("cancellation")
    sched = scheduler_for(target["provider"], target["model"], target.get("key_name"))
    client = _client(target, timeout=sched.limits.request_timeout_s)
    request = scheduler.Request(uuid.uuid4().hex, target["provider"], target["model"],
                                int(estimate or SCHEDULER_COMPLETION_ALLOWANCE),
                                payload=lambda: send(client, target))
    out = sched.submit(request, cancellation.current())
    target["scheduler"] = out.public()
    if out.status == "ok":
        sched.observe_headers(target.get("rate_limit_headers"))
        return out.result
    if out.status == "cancelled":
        raise cancellation.cancelled_with(_provider_from_detail(out.detail))
    if out.status in ("error", "timeout") and sched.stopped and str(sched.stopped).endswith(":" + request.request_id):
        # this very request (provider 5xx / timeout) stopped the scheduler: shown as a stop, never retried or switched
        error = RateLimited(f"Scheduler: stopped ({out.detail})")
        error.__cause__ = out.error
        error.factthread_budget_exhausted = {"kind": "stopped", "detail": str(out.detail or "")}
        error.factthread_no_fallback = True
        raise error
    if out.status == "error" and out.error is not None:
        raise out.error  # existing fallback rules decide what happens next
    if out.status in ("rate_limited", "parked", "stopped", "budget_exhausted", "max_wait_exceeded"):
        retry = None if out.retry_at is None else max(0.0, out.retry_at - time.time())
        error = RateLimited(f"Scheduler: {out.status} ({out.detail or 'provider quota'})", retry_after=retry)
        if out.error is not None:
            error.__cause__ = out.error
        if out.status == "budget_exhausted":   # a local cumulative budget, not a provider limit: shown as such
            error.factthread_budget_exhausted = {
                "kind": "tokens" if str(out.detail).startswith("token") else "requests", "detail": str(out.detail or "")}
        elif out.status == "stopped":   # a persisted stop (429 / 5xx / timeout): not retryable, shown with its reason
            error.factthread_budget_exhausted = {"kind": "stopped", "detail": str(out.detail or "")}
    elif out.status == "too_large":   # never fits the token budget: fail fast, no fallback, no retry
        error = RequestTooLarge(f"Scheduler: too_large ({out.detail})")
    else:  # timeout, unknown_needs_resolution, abandoned, provider_mismatch
        error = RuntimeError(f"Scheduler: {out.status} ({out.detail})")
    error.factthread_no_fallback = True
    raise error


def call_with_fallback(model: str, send, estimate: int | None = None):
    """Call send(client, target). A later provider is used only when that route is allowed."""
    if offline_enabled():
        raise RuntimeError("Offline mode (FACTTHREAD_OFFLINE): model calls are disabled; no provider was called. "
                           "The fixed_rules baseline was not substituted.")
    if _flag("FACTTHREAD_ALPHA"):   # Private Alpha: checked before any key lookup or provider attempt
        problems = _alpha_guard_errors()
        if not scheduler_enabled() and not any("FACTTHREAD_SCHEDULER" in p for p in problems):
            problems.append("FACTTHREAD_SCHEDULER is off: real model calls are not allowed without the scheduler")
        problems += [f"provider {t['provider']} is not allowed in the alpha" for t in provider_chain(model)
                     if t["provider"] != "cerebras"]
        problems += _alpha_purpose_errors()   # extraction-smoke: extraction requests only
        if problems:
            raise AlphaGuardError("Alpha guard: no provider was called. " + "; ".join(problems))
    targets = available_targets(model)
    errors: list[str] = []
    attempts: list[dict] = []
    scheduled = scheduler_enabled()
    for index, target in enumerate(targets):
        attempt = _attempt(target)
        client = None if scheduled else _client(target)
        try:
            result = _scheduled_send(target, send, estimate) if scheduled else send(client, target)
        except Exception as exc:  # noqa: BLE001 — an allowed provider may follow a failed one
            attempt["error"] = type(exc).__name__
            attempt.update(_provider_error_details(exc))
            if scheduled and target.get("scheduler"):
                attempt["scheduler"] = target["scheduler"]
            attempts.append(attempt)
            errors.append(f"{target['provider']} {target['model']}: {type(exc).__name__}")
            if getattr(exc, "factthread_no_fallback", False) or (scheduled and is_rate_limit(exc)):
                _fail("Model request not completed (scheduler). " + " ".join(errors)
                      + " No other provider was tried. The fixed_rules baseline was not substituted.", exc, attempts)
            if index == len(targets) - 1 or not should_fallback(exc):
                message = "Model request failed. " + " ".join(errors) + " The fixed_rules baseline was not substituted."
                if ALLOW_OPENROUTER_FALLBACK and not ALLOW_PAID and model == GROQ_MODEL and target["provider"] == "groq":
                    message += " OpenRouter was not called because openai/gpt-oss-120b is not a confirmed free model there."
                _fail(message, exc, attempts)
            continue
        attempt["ok"] = True
        if scheduled and target.get("scheduler"):   # the ledger entry behind this successful attempt
            attempt["scheduler"] = target["scheduler"]
        attempts.append(attempt)
        target["attempts"] = attempts
        return result, target
    raise RuntimeError("No model provider was called. The fixed_rules baseline was not substituted.")


def _complete(
    messages: list[dict[str, str]], model: str, temperature: float, include_usage: bool,
    response_format: dict | None = None,
    max_completion_tokens: int | None = None,
    reasoning_effort: str | None = None,
):
    max_completion_tokens = _effective_max_completion(max_completion_tokens)

    def send(client, target):
        kwargs = {
            "model": target["model"],
            "temperature": temperature,
            "messages": messages,
        }
        if response_format is not None:
            kwargs["response_format"] = response_format
        if max_completion_tokens is not None:
            kwargs["max_completion_tokens"] = max_completion_tokens
        if reasoning_effort is not None:   # only callers that ask for it (Article/PDF extraction); never by default
            kwargs["reasoning_effort"] = reasoning_effort
        extra: dict = {}
        if target["provider"] == "openrouter":
            extra["models"] = target["models"]
            if include_usage:
                extra["usage"] = {"include": True}
        if extra:
            kwargs["extra_body"] = extra
        try:
            completions = client.chat.completions
            raw_api = getattr(completions, "with_raw_response", None)
            if raw_api is None:
                return completions.create(**kwargs)
            raw_response = raw_api.create(**kwargs)
            target["http_status"] = getattr(raw_response, "status_code", None)
            target["rate_limit_headers"] = _rate_limit_headers(getattr(raw_response, "headers", None))
            return raw_response.parse()
        except Exception as exc:
            try:
                exc.factthread_request_parameters = {
                    key: value for key, value in kwargs.items()
                    if key.lower() not in {"api_key", "authorization", "headers"}
                }
            except Exception:
                pass
            raise

    estimate = None
    if scheduler_enabled():
        estimate = _pipeline_module("scheduler").estimate_tokens(
            sum(len(str(m.get("content") or "")) for m in messages),
            max_completion_tokens if max_completion_tokens is not None else SCHEDULER_COMPLETION_ALLOWANCE)
    return call_with_fallback(model, send, estimate=estimate)


if __name__ == "__main__":
    spec = """
task: extract_bay_adjustment
output_format: json
fields: [bay, tier, row, action]
"""
    print(ask_llm(spec, "Move the container in bay 12 row 3 tier 2 to bay 14."))
