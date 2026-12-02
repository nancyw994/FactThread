"""Offline / dry-run adapters for the dev environment (``offline-adapters-1``). Default off: ``FACTTHREAD_OFFLINE``.

With the flag on, ``check_server.main`` builds ``App(**app_kwargs())`` so that EVERY outbound step is a fake:
    search    ``fake_search``  ranks the synthetic corpus (tests/fixtures/offline_corpus.json) by word overlap
    fetch     ``fake_getter``  serves only those synthetic pages; any other URL gets an error, never a request
    judge     ``dry_run_complete`` a ``DryRunProvider`` reply (scenario from FACTTHREAD_DRY_RUN_SCENARIO: ok,
              rate_limit, timeout, invalid_json, error); an ok reply is always ``insufficient_evidence`` with a
              "DRY RUN" explanation, so no dry-run output can look like a real verdict
    extract   ``fake_extract`` splits article text into sentences (no model)
and ``scripts/llm_client`` refuses every real model call (FACTTHREAD_OFFLINE guard). With FACTTHREAD_SCHEDULER on,
dry-run judge calls also go through a ``pipeline/scheduler.Scheduler`` for provider ``dry_run``.
Explicitly authorised local caches are not wired: the offline corpus is the only page source.
"""

from __future__ import annotations

import html
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "pipeline",):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import dry_run_provider  # noqa: E402

VERSION = "offline-adapters-1"
ENV = "FACTTHREAD_OFFLINE"
SCENARIO_ENV = "FACTTHREAD_DRY_RUN_SCENARIO"
CORPUS = ROOT / "tests" / "fixtures" / "offline_corpus.json"
_STOP = {"the", "a", "an", "of", "in", "on", "for", "and", "or", "to", "was", "were", "is", "are", "by", "at", "with",
         "that", "this", "it", "as", "from", "after", "be", "has", "had", "have"}


def enabled(env: Mapping[str, str] | None = None) -> bool:
    raw = (os.environ if env is None else env).get(ENV)
    return str(raw or "off").strip().lower() in {"on", "1", "true", "yes"}   # same rule as recovery._flag


def _load(path: Path = CORPUS) -> dict[str, dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    base = data["base_url"]
    out = {}
    for page in data["pages"]:
        url = base + page["slug"]
        body = "".join(f"<p>{html.escape(p)}</p>" for p in page["paragraphs"])
        out[url] = {"url": url, "title": page["title"], "text": " ".join(page["paragraphs"]),
                    "html": f"<html><head><title>{html.escape(page['title'])}</title></head><body><article><h1>{html.escape(page['title'])}</h1>{body}</article></body></html>"}
    return out


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOP and len(w) > 1}


class OfflineAdapters:
    def __init__(self, corpus: Path = CORPUS, scenario: str | None = None, env: Mapping[str, str] | None = None):
        env = os.environ if env is None else env
        self.pages = _load(corpus)
        self.scenario = (scenario or env.get(SCENARIO_ENV) or "ok").strip().lower()
        if self.scenario not in dry_run_provider.SCENARIOS:
            raise ValueError(f"unknown {SCENARIO_ENV}: {self.scenario}")
        self.provider = dry_run_provider.DryRunProvider(default=self.scenario, content=self._judge_reply,
                                                        hang_s=2.0)
        self.searches: list[str] = []
        self.fetches: list[str] = []
        self._scheduler = None
        if str(env.get("FACTTHREAD_SCHEDULER") or "off").strip().lower() in {"on", "1", "true", "yes"}:
            import scheduler

            # FACTTHREAD_DRY_RUN_SCHED_STATE_DIR: a separate dry-run ledger, never the real one (FACTTHREAD_SCHED_STATE_DIR)
            dry_dir = str(env.get("FACTTHREAD_DRY_RUN_SCHED_STATE_DIR") or "").strip()
            state_path = Path(dry_dir) / "dry_run__dry-run.json" if dry_dir else None
            self._scheduler = scheduler.Scheduler("dry_run", "dry-run", scheduler.limits_for("dry_run", env),
                                                  lambda payload, timeout: self.provider(payload, timeout=timeout),
                                                  state_path=state_path)
            saved = scheduler.load_state(state_path) if state_path else None
            if saved:
                self._scheduler.restore(saved)

    # ---------------------------------------------------------------- search / fetch
    def search(self, query: str, limit: int = 5) -> tuple[list[dict[str, str]], None]:
        self.searches.append(query)
        q = _words(query)
        scored = sorted(((len(q & _words(p["title"] + " " + p["text"])), url) for url, p in self.pages.items()),
                        reverse=True)
        hits = [{"url": url, "title": self.pages[url]["title"], "quote": self.pages[url]["text"][:160]}
                for score, url in scored if score >= 2][: max(1, int(limit or 5))]
        return hits, None

    def getter(self, url: str) -> dict[str, Any]:
        self.fetches.append(url)
        page = self.pages.get(url)
        if page is None:
            return {"http_status": None, "final_url": url, "raw": "", "truncated": False,
                    "error": "offline mode: only synthetic fixture pages are served; nothing was fetched"}
        return {"http_status": 200, "final_url": url, "raw": page["html"], "truncated": False, "error": None,
                "content_type": "text/html"}

    # ---------------------------------------------------------------- judge (dry-run provider)
    def _judge_reply(self, payload: Any) -> str:
        user = ""
        if isinstance(payload, dict):
            user = str((payload.get("messages") or [{}])[-1].get("content") or "")
        packet: dict[str, Any] = {}
        try:
            import injection

            packet = injection.packet_from_user(user) or {}
        except Exception:  # noqa: BLE001 - a non-judge prompt still gets a dry-run reply
            packet = {}
        explanation = dry_run_provider.DRY_RUN_NOTE + " The verdict is a placeholder, not a judgement."
        limitations = ["Offline dev mode: synthetic corpus, dry-run judge."]
        if isinstance(packet, dict) and packet.get("evidence"):
            return json.dumps({"verdict": "insufficient_evidence", "evidence_ids": [packet["evidence"][0]["evidence_id"]],
                               "explanation": explanation, "limitations": limitations})
        spans = packet.get("supplied_spans") if isinstance(packet, dict) else None
        return json.dumps({"verdict": "insufficient_evidence", "explanation": explanation,
                           "evidence_refs": [spans[0]] if spans else [], "limitations": limitations})

    def complete(self, system: str, user: str) -> str:
        payload = {"messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if self._scheduler is None:
            return self.provider(payload).content
        import scheduler
        import uuid

        out = self._scheduler.submit(scheduler.Request(uuid.uuid4().hex, "dry_run", "dry-run",
                                                       scheduler.estimate_tokens(len(system) + len(user), 512),
                                                       payload=payload))
        if out.status == "ok":
            return out.result.content
        if out.status == "cancelled":
            import cancellation
            import re as _re

            m = _re.search(r"provider: ([\w:]+)", out.detail or "")
            raise cancellation.cancelled_with(m.group(1) if m else None)
        if out.error is not None:
            raise out.error
        error = RuntimeError(f"429 rate limit (scheduler {out.status})" if out.status in
                             ("parked", "stopped", "budget_exhausted", "max_wait_exceeded") else f"scheduler {out.status}")
        if out.status == "budget_exhausted":   # same marker llm_client sets for a real provider
            error.factthread_budget_exhausted = {
                "kind": "tokens" if str(out.detail).startswith("token") else "requests", "detail": str(out.detail or "")}
        raise error

    # ---------------------------------------------------------------- article extraction
    def extract(self, text: str, repair: list[str] | None = None) -> dict[str, Any]:
        claims = []
        for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
            sentence = sentence.strip()
            if len(sentence.split()) >= 4:
                claims.append({"source_quote": sentence, "normalized_claim": sentence,
                               "category": "checkable_fact", "missing_context": []})
        return {"claims": claims[:20]}

    def app_kwargs(self) -> dict[str, Any]:
        return {"search": self.search, "getter": self.getter, "complete": self.complete, "extract": self.extract}
