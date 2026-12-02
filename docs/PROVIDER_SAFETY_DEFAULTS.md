# Provider safety defaults (intentional behaviour change)

Private Alpha preflight, item A (approved by Nancy, t137u).

| Switch | Old code default | New code default | How to opt in |
|---|---|---|---|
| `FACTTHREAD_OPENROUTER_FALLBACK` | **on** | **off** | set `FACTTHREAD_OPENROUTER_FALLBACK=true`; dev CLIs: `--openrouter-fallback` |
| `FACTTHREAD_ALLOW_PAID` | off | off (unchanged) | `FACTTHREAD_ALLOW_PAID=true` (never for the alpha) |
| `acquire_url.judge_acquired(..., allow_openrouter_fallback=)` and `acquire_url` batch helper | `True` | `False` | pass `True` |
| `--no-openrouter-fallback` on `acquire_url.py`, `judge_evidence.py`, `search_evidence.py` | needed to turn it off | the default; still accepted | `--openrouter-fallback` |

What this changes:

* A process that set nothing used to put OpenRouter after Groq for confirmed-free OpenRouter models. It no longer
  does. `gpt-oss-120b` was never routed to OpenRouter without `FACTTHREAD_ALLOW_PAID` (billed there), and the
  product's check path already passed `allow_openrouter_fallback=False` explicitly, so the web app's routing for
  the shipped model doesn't change. Dev CLIs and library callers that relied on the old default do.
* **This part is not covered by a parity claim.** Flag-off byte parity (`tests/test_adaptive_integration.py`)
  still holds for everything else, and the suite passes unchanged, but a run relying on the old OpenRouter
  default is intentionally different.
* The fallback flag stays independent of the paid switch: opting into OpenRouter still never allows paid models.

Tests: `tests/test_provider_safety_defaults.py` (fresh interpreter per case: defaults off, Cerebras-only chain,
explicit opt-in, garbage values stay off, library and CLI defaults).
