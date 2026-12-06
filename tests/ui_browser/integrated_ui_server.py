"""Mock server for the headless-browser check of the Integrated 1.1 UI wiring (t224u Track B).

Runs the real web/check_server.py App + HTTP handler with BOTH flags on and synthetic fixtures (the same ones as
tests/test_integrated_verification.py): no network search, no page fetch, no model request. Claims are routed to the
four outcome classes by their text; article mode uses a fixture extractor (one claim per paragraph). Usage: python tests/ui_browser/integrated_ui_server.py PORT"""

from __future__ import annotations

import os
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "pipeline"), str(ROOT / "web"), str(ROOT / "tests")]
os.environ["FACTTHREAD_UI_INTEGRATED_VERIFICATION"] = "on"
os.environ["FACTTHREAD_INTEGRATED_VERIFICATION"] = "on"
for name in ("FACTTHREAD_ALPHA", "FACTTHREAD_SCHED_STATE_DIR", "FACTTHREAD_CLAIM_INTELLIGENCE"):
    os.environ.pop(name, None)

import check_server  # noqa: E402
import external_search  # noqa: E402
import integrated_product  # noqa: E402
import test_integrated_verification as T  # noqa: E402
import test_integrated_product as P  # noqa: E402

COMPLETED = T.QCLAIM
NO_EVIDENCE = "Nowhereland has a magnitude 9 earthquake every 40 years on average."
FAILURE = "Quakeland records a magnitude 8 earthquake roughly every 14 years."
CLARIFY = T.QUOTE_CLAIM
INSUFFICIENT = "Quakeland's catalog lists a magnitude 8 earthquake every 14 years on average."
SEARCH_DOWN = "Offlineland has a magnitude 7 earthquake every 5 years on average."
PAGES = {**T.pages_quake(), **T.quote_pages()}
# the real Tavily adapter over a fake transport that answers 429 (benched, never retried); fake key, temp ledger, no socket
_DOWN = external_search.ExternalSearch(
    api_key="tvly-OFFLINE-UI-CHECK", http_post=lambda url, headers, body, timeout: (429, '{"detail": {"error": "rate limit"}}'),
    ledger=external_search.TavilyLedger(Path(tempfile.mkdtemp(prefix="ft-mvp-ui-ledger-")) / "tavily__ui_check.json", 5, "ui_check"))


def search(q, limit):
    if "Offlineland" in q:
        return _DOWN.scoped()(q, limit)
    if "Nowhereland" in q:
        return [{"title": "gone", "url": "https://gone.example/nowhere", "quote": ""}], None
    if "chemicals" in q:
        urls = [T.QPAGE]
    else:
        urls = [T.OFFICIAL, T.NEWS]
    return [{"title": PAGES[u][0], "url": u, "quote": ""} for u in urls][:limit], None


def complete(system, user):
    by_url: dict[str, list[str]] = {}
    for e, u in T.packet_ids(user).items():
        by_url.setdefault(u, []).append(e)
    if "chemicals" in user:
        e = by_url[T.QPAGE][0]
        return T.reply("supported", [T.unit("U1", "The quoted words appear in a record of the statement", "supported", [e],
                                            kind="quotation", consistency="exact", material_difference=False)], [e])
    if "catalog lists" in user:
        e = by_url[T.NEWS][0]
        return T.reply("insufficient_evidence", [T.unit("U1", INSUFFICIENT, "unverified", [], kind="number",
                                                        consistency="not_addressed", material_difference=False)], [e])
    if "roughly every 14 years" in user:
        return T.reply("supported", [T.unit("U1", FAILURE, "supported", ["ev_0000000000000000"])], ["ev_0000000000000000"])
    return T.approx_supported(by_url)


ARTICLE = COMPLETED + "\n\n" + INSUFFICIENT


def extract(text, repair):
    """Article-mode fixture: every paragraph is one checkable claim (no model)."""
    paras = [p.strip() for p in text.split("\n\n") if p.strip()]
    return {"claims": [{"source_quote": p, "normalized_claim": p, "category": "checkable_fact", "missing_context": []} for p in paras]}


def plan_for(text, complete=None):
    return {"plan": T.quote_plan()} if text == CLARIFY else None


def no_live(*_a, **_k):
    raise AssertionError("live adapter")


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    check_server._user_claim_plan = plan_for
    integrated_product._live_complete = no_live
    tmp = tempfile.mkdtemp(prefix="ft-mvp-ui-")
    app = check_server.App(search=search, getter=P.Getter(PAGES), complete=complete, extract=extract, jobs_dir=Path(tmp) / "jobs",
                           cache_dir=Path(tmp) / "pages", sleeper=lambda s: None, rng=lambda: 0)
    server = check_server.serve(app, port)
    print(f"READY http://127.0.0.1:{server.server_address[1]}", flush=True)
    threading.Event().wait()


if __name__ == "__main__":
    main()
