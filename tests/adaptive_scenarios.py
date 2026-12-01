"""Deterministic offline scenarios for the FACTTHREAD_ADAPTIVE_READING integration (fake search, fetch and model).

``run_all()`` drives the shipped entry points: ``search_evidence.investigate`` (single claim, iterative round 2,
repair, citation failure, rate limit, input-article-only) and the web server (single-claim job, chat message,
article check). It returns normalised records, public views and every (system, user) prompt the model saw, so a
flag-off run can be compared byte-for-byte with the golden captured from HEAD 1141e71
(``tests/fixtures/adaptive_flag_off_golden.json``). The fake model answers both citation protocols.
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for _sub in ("pipeline", "web"):
    if str(ROOT / _sub) not in sys.path:
        sys.path.insert(0, str(ROOT / _sub))

import check_server  # noqa: E402
import injection  # noqa: E402
import search_evidence  # noqa: E402

CLAIM = "The Harbor Bridge reopened to traffic on 4 March 2025 after repairs on the main span."
PAGES = {
    "https://news.example/a": "The Harbor Bridge reopened to traffic after repairs on the main span, the mayor said at a press event.",
    "https://gov.example/c": "Official record: the Harbor Bridge reopened to traffic on 4 March 2025 after repairs on the main span were signed off.",
    "https://gov.example/d": "Official record: the Harbor Bridge reopened to traffic on 11 March 2025 after repairs on the main span were signed off.",
    "https://blog.example/long": " ".join(
        [f"Paragraph {i}: the city council discussed ferry timetables and harbour parking on day {i}." for i in range(1, 90)]
        + ["Official record: the Harbor Bridge reopened to traffic on 4 March 2025 after repairs on the main span were signed off."]
        + [f"Paragraph {i}: unrelated notes about the marina and the fish market on day {i}." for i in range(90, 160)]
    ),
}
VOLATILE = re.compile(r"^as_of$|^retry_after_s$|(^|_)(at|elapsed|elapsed_s|seconds|ms|time|timestamp|created|updated|started|finished|duration|latency)$|_at$|_ms$|elapsed")
HEXID = re.compile(r"\b[0-9a-f]{12,64}\b")
ISO = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?([+-]\d\d:\d\d|Z)?")


class Limited(RuntimeError):
    def __init__(self) -> None:
        super().__init__("429 rate limit")
        self.retry_after = 900
        self.status_code = 429


def html(url: str) -> dict:
    body = PAGES.get(url)
    if body is None:
        return {"http_status": 404, "final_url": url, "raw": "", "truncated": False, "error": "HTTP 404"}
    return {"http_status": 200, "final_url": url, "raw": f"<html><title>t</title><body><p>{body}</p></body></html>",
            "truncated": False, "error": None}


def _refs(packet: dict, want: str | None) -> tuple[str, list[dict], str]:
    """(text the model sees, refs pointing at the chosen pieces, protocol) for either citation protocol."""
    if "evidence" in packet:  # Evidence-ID packet
        pieces = packet["evidence"]
        chosen = [p for p in pieces if want and want in p["text"]] or pieces[-1:]
        return " ".join(p["text"] for p in pieces), [{"evidence_id": p["evidence_id"]} for p in chosen], "evidence_id"
    spans = packet["supplied_spans"]
    chosen = [s for s in spans if want and want in s["quote"]] or spans
    return " ".join(s["quote"] for s in spans), chosen, "shipped"


class Model:
    """Fake judge. ``mode``: honest | repair (first reply cites a fabricated span) | fabricate | limited."""

    def __init__(self, mode: str = "honest") -> None:
        self.mode = mode
        self.prompts: list[list[str]] = []
        self.judged = False

    def __call__(self, system: str, user: str) -> str:
        self.prompts.append([system, user])
        self.judged = True
        if self.mode == "limited":
            raise Limited()
        packet = injection.packet_from_user(user)
        if "skeptic" in system:
            return json.dumps({"adversarial": "Harbor Bridge reopening date", "neutral": "Harbor Bridge reopened"})
        text, refs, protocol = _refs(packet, "March 2025")
        verdict = "supported" if "4 March 2025" in text else "refuted" if "11 March 2025" in text else "insufficient_evidence"
        bad = self.mode == "fabricate" or (self.mode == "repair" and len(self.prompts) == 1)
        if bad:
            refs = ([{"evidence_id": "ev_0000000000000000"}] if protocol == "evidence_id"
                    else [{**refs[0], "quote": "The bridge was never closed."}])
        key = "evidence_refs"
        return json.dumps({"verdict": verdict, "explanation": "From the supplied evidence.", key: refs, "limitations": []})


class Search:
    """Round 1 returns ``first``; searches after the first model call return ``later``."""

    def __init__(self, model: Model, first=("https://news.example/a",), later=("https://gov.example/c",)) -> None:
        self.model, self.first, self.later = model, first, later
        self.queries: list[list[Any]] = []

    def __call__(self, query: str, limit: int):
        urls = self.later if self.model.judged else self.first
        self.queries.append([query, limit, list(urls)])
        return [{"url": u, "title": "t", "quote": "s"} for u in urls], None


def normalise(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: normalise(v) for k, v in sorted(value.items()) if not VOLATILE.search(str(k))}
    if isinstance(value, list):
        return [normalise(v) for v in value]
    if isinstance(value, str):
        value = ISO.sub("<time>", value)
        return HEXID.sub("<hex>", value) if not value.startswith(("ev_", "src_")) else value
    return value


def _investigate(name: str, *, mode="honest", first=("https://news.example/a",), later=("https://gov.example/c",),
                 iterative=True, input_source_url=None) -> dict:
    model = Model(mode)
    search = Search(model, first, later)
    with tempfile.TemporaryDirectory() as tmp:
        out = search_evidence.investigate(
            [{"id": "c1", "claim": CLAIM}], search=search, getter=html, judge="llm", model="stub", complete=model,
            cache_dir=Path(tmp), allow_openrouter_fallback=False, allow_paid=False, iterative=iterative,
            compound_policy=False, input_source_url=input_source_url, sleeper=lambda s: None, rng=lambda: 0)
    record = out["claims"][0]
    return {"record": normalise(record), "view": normalise(check_server.public_view(record)),
            "prompts": model.prompts, "queries": search.queries}


class _Server:
    def __init__(self, model: Model, search: Search, extract=None) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        options = {"extract": extract} if extract else {}
        self.app = check_server.App(search=search, getter=html, complete=model, jobs_dir=root / "jobs",
                                    cache_dir=root / "pages", sleeper=lambda s: None, rng=lambda: 0, **options)
        self.server = check_server.serve(self.app, 0)
        host, port = self.server.server_address
        self.base = f"http://{host}:{port}"

    def req(self, method: str, path: str, payload: dict | None = None) -> dict:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(self.base + path, data=data, method=method, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))

    def wait(self, path: str, done=("done", "extracted", "error")) -> dict:
        deadline = time.time() + 10
        last: dict = {}
        while time.time() < deadline:
            last = self.req("GET", path)
            if last.get("status") in done:
                return last
            time.sleep(0.02)
        raise AssertionError(f"still running: {last}")

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.app.store.close()
        self.tmp.cleanup()


def _check_job() -> dict:
    model = Model()
    search = Search(model)
    server = _Server(model, search)
    try:
        job = server.req("POST", "/api/jobs", {"claim": CLAIM})
        view = server.wait(f"/api/jobs/{job['id']}")
    finally:
        server.close()
    return {"view": normalise(view), "prompts": model.prompts}


def _chat() -> dict:
    model = Model()
    search = Search(model)
    server = _Server(model, search)
    try:
        conv = server.req("POST", "/api/conversations", {"title": ""})
        out = server.req("POST", f"/api/conversations/{conv['id']}/messages", {"text": CLAIM})
        view = server.wait(f"/api/jobs/{out['run']['id']}")
    finally:
        server.close()
    return {"view": normalise(view), "prompts": model.prompts}


def _extract(text: str, repair: Any) -> dict:
    return {"claims": [{"source_quote": CLAIM, "normalized_claim": CLAIM, "category": "checkable_fact", "missing_context": []}]}


def _article() -> dict:
    model = Model()
    search = Search(model)
    server = _Server(model, search, extract=_extract)
    try:
        job = server.wait(f"/api/articles/{server.req('POST', '/api/articles', {'text': CLAIM})['id']}")
        ids = [item["id"] for item in job["candidates"]]
        server.req("POST", f"/api/articles/{job['id']}/check", {"ids": ids})
        checked = server.wait(f"/api/articles/{job['id']}", done=("done", "error"))
    finally:
        server.close()
    return {"claims": normalise(checked.get("claims")), "status": checked.get("status"), "prompts": model.prompts}


def run_all() -> dict:
    return {
        "iterative_round2_supported": _investigate("r2s"),
        "iterative_round2_refuted": _investigate("r2r", later=("https://gov.example/d",)),
        "single_pass": _investigate("single", first=("https://gov.example/c",), iterative=False),
        "long_page": _investigate("long", first=("https://blog.example/long", "https://missing.example/x"), iterative=False),
        "repair_then_ok": _investigate("repair", mode="repair", first=("https://gov.example/c",), iterative=False),
        "citation_fabricated": _investigate("fab", mode="fabricate", first=("https://gov.example/c",), iterative=False),
        "rate_limited": _investigate("limited", mode="limited", first=("https://gov.example/c",), iterative=False),
        "input_article_only": _investigate("input", first=("https://gov.example/c",), iterative=False,
                                           input_source_url="https://gov.example/c"),
        "check_job": _check_job(),
        "chat": _chat(),
        "article": _article(),
    }


if __name__ == "__main__":
    json.dump(run_all(), sys.stdout, ensure_ascii=False, indent=1, sort_keys=True)
