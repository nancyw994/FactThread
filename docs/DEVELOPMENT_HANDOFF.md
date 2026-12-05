# FactThread development handoff

FactThread — **Follow the evidence.** This private-alpha candidate is conversational information intelligence: claim understanding, evidence acquisition and grounded reasoning flow into a verification state and report. The core reasoning architecture is frozen; do not run new benchmarks or modify frozen evaluation artifacts for release polish.

The candidate branch is `candidate/integrated-1.1.1`, based on `0f96444`; integrated reference `755c7b4`, UI integration `35eae1f`, reliability candidate `8d053c0`, and failed-result reuse fix `bd3cf81` are available locally. Brand assets are in `web/static/brand/`. Read `README.md`, `ALPHA_FINALIZATION_DRAFT.md` and `ALPHA_SECURITY_REVIEW.md` before operating or releasing.

A prior 100-request project allocation began at cumulative 61. The authoritative scheduler now records 109 sent, so 48 were consumed from that allocation and 52 remain allocated. The persisted hard cap is intentionally locked at 109. Never reset or raise it without separate authorization; provider-side quota and search charges are separate. No live acceptance run has been authorized.

For the locked cumulative ceiling, the guard accepts `FACTTHREAD_ALPHA_AUTHORIZED_CUMULATIVE_CAP=109` only with a valid existing scheduler ledger and a configured cap no greater than 109. The legacy phase and other safety rules still apply. A higher cap requires a separately approved owner-only authorization record bound to that ledger and a matching configuration, without a code change. See `LOCAL_ALPHA_INVENTORY.md` for local versus external gates.

Tavily is the intended primary search provider; `FACTTHREAD_SEARCH_PROVIDER=tavily` opts in and a key must be supplied privately. DDGS is the existing fallback for missing or invalid configuration; availability has historically been unreliable. Tavily has its own cumulative product ledger and cap. Check both counters and the private-alpha guard before any separately approved live activity.

Run offline tests with `FACTTHREAD_OFFLINE=1` for local exploration and `python scripts/run_tests_offline.py` for network-blocked test execution. Browser screenshots use a synthetic local server; a mocked pass does not validate live provider behavior. Document upload requires an operational OS parser sandbox and OCR for scans.

No external access is approved. Outstanding release gates include target-environment security and retention review, provider and dependency licensing, verified aggregate budget enforcement, complete browser workflows, and explicit approval for the bounded acceptance test. Preserve user changes and data; do not reset, push or deploy as part of handoff.
