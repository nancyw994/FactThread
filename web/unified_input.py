"""M2 unified input: state management + dispatch adapter over the EXISTING App methods (``unified-input-1``).

Default off (``FACTTHREAD_UNIFIED_INPUT``); with the flag off the server has no /unified page and no /api/unified
endpoint. Nothing here re-implements the pipeline: every dispatch calls an existing ``web/check_server.App`` method
(start / post_message / followup / fetch_article / articles.start_extract / get_document). The router
(``web/intent_router.py``) is deterministic; a decision that is not ``ready`` never starts work.

Dispatch matrix (intent / target kind -> existing call):
    check_claim     claim               App.post_message(conv, {text, mode}) or App.start(text, mode)
    check_document  url                 App.fetch_article(url) -> App.articles.start_extract(text, final_url)
                    upload              App.get_document(id)  -> App.articles.start_extract(text, None, id)
                    text                App.articles.start_extract(text, None, None)
                    (claims are then selected and checked with the existing /api/articles/<id>/check flow)
    inspect_source  url                 App.fetch_article(url): fetch record + excerpt, no verdict
                    upload              App.get_document(id): ingest summary + excerpt, no verdict
    followup        record              App.post_message(conv, {followup: {...}}) or App.followup(run, type)
    recheck         record              same, follow-up type ``recheck`` (fresh retrieval, existing code)
                    article claim       App.article_followup(article, candidate, type) (existing article follow-ups)
    record_answer   record / claim      NOTHING is started: why / evidence / sources / uncertain / warning / excerpt
                                        are read from the saved record (App.snapshot / article view); no model call,
                                        no retrieval, no new task (Sprint 2)
    unsupported     -                   nothing is called; the missing capability is named

Every dispatched result says whether it created a new task (``new_task``): checks, follow-ups and rechecks do,
record answers never do.
"""

from __future__ import annotations

import threading
import uuid
from typing import Any, Mapping

import intent_router as router

VERSION = "unified-input-2"
ENV = "FACTTHREAD_UNIFIED_INPUT"
DEFAULT_CONVERSATION = "_default"
EXCERPT_CHARS = 400


def enabled(env: Mapping[str, str] | None = None) -> bool:
    import os

    raw = (os.environ if env is None else env).get(ENV)
    return str(raw or "off").strip().lower() in {"on", "1", "true", "yes"}   # same rule as recovery._flag


class UnifiedSessions:
    """Per-conversation state: active run / article, pending clarification, decision history (in memory)."""

    def __init__(self, app: Any, *, offline: bool = False):
        self.app = app
        self.offline = offline
        self.lock = threading.Lock()
        self.sessions: dict[str, dict[str, Any]] = {}

    # ---------------------------------------------------------------- state
    def _session(self, key: str) -> dict[str, Any]:
        return self.sessions.setdefault(key, {"active_run_id": None, "active_article_id": None, "pending": None,
                                              "history": []})

    def _key(self, conversation_id: str | None, owner: str | None) -> str:
        if self.app.auth.enabled is True:
            if not owner:
                raise KeyError("owner")
            if conversation_id and not self.app._mine("conversation", conversation_id, owner):
                raise KeyError(conversation_id)
            return conversation_id or f"{DEFAULT_CONVERSATION}:{owner}"
        return conversation_id or DEFAULT_CONVERSATION

    def state(self, conversation_id: str | None, owner: str | None = None) -> dict[str, Any]:
        key = self._key(conversation_id, owner)
        with self.lock:
            s = dict(self._session(key))
        s["history"] = s["history"][-20:]
        s["context"] = self.context(key)
        s["offline"] = self.offline
        s["version"] = VERSION
        return s

    def context(self, key: str, run_override: str | None = None) -> dict[str, Any]:
        with self.lock:
            s = self._session(key)
            run_id, article_id = run_override or s["active_run_id"], s["active_article_id"]
        ctx: dict[str, Any] = {"active_run_id": None, "active_article_id": article_id}
        if run_id:
            try:
                snap = self.app.snapshot(run_id)
                ctx.update(active_run_id=run_id, active_run_status=snap.get("status"),
                           active_run_kind=snap.get("kind"), active_claim=snap.get("claim"))
            except KeyError:
                pass
        return ctx

    # ---------------------------------------------------------------- entry point
    def handle(self, payload: Mapping[str, Any], owner: str | None = None) -> dict[str, Any]:
        try:
            req = router.parse_request(payload)
        except ValueError as exc:
            return {"state": "invalid", "error": str(exc), "version": VERSION}
        if req.conversation_id and self.app.store.get_conversation(req.conversation_id) is None:
            raise KeyError(req.conversation_id)
        key = self._key(req.conversation_id, owner)
        # with auth on, another user's conversation / run / upload is reported as missing, never used
        if req.conversation_id and not self.app._mine("conversation", req.conversation_id, owner):
            raise KeyError(req.conversation_id)
        if req.target_run_id and not self.app._mine("run", req.target_run_id, owner):
            raise KeyError(req.target_run_id)
        if req.target_article_id and not self.app._mine("article", req.target_article_id, owner):
            raise KeyError(req.target_article_id)
        for att in req.attachments:
            if not self.app._mine("upload", att.upload_id, owner):
                raise KeyError(att.upload_id)
        choice = payload.get("choice")
        if choice is not None:
            decision = self._from_choice(key, payload.get("pending_id"), choice, req)
            if isinstance(decision, dict):
                return decision
        else:
            decision = router.route(req, self.context(key, req.target_run_id))
        out: dict[str, Any] = {"decision": decision.public(), "version": VERSION, "offline": self.offline}
        if decision.state != "ready" or payload.get("dry_route"):
            pending_id = None
            if decision.options and not payload.get("dry_route"):
                pending_id = uuid.uuid4().hex[:12]
                with self.lock:
                    self._session(key)["pending"] = {"id": pending_id, "decision": decision.public()}
            out.update(state=decision.state if not payload.get("dry_route") else "routed", pending_id=pending_id,
                       action=None)
            self._log(key, req, decision, None)
            return out
        try:
            result = self.dispatch(decision, req, owner)
        except KeyError:
            result = {"action": None, "ok": False, "error": "not found"}
        except (RuntimeError, ValueError) as exc:
            result = {"action": None, "ok": False, "error": str(exc)}
        with self.lock:
            s = self._session(key)
            s["pending"] = None
            if result.get("run_id"):
                s["active_run_id"] = result["run_id"]
            if result.get("article_id"):
                s["active_article_id"] = result["article_id"]
        self._log(key, req, decision, result)
        out.update(state="dispatched" if result.get("ok") else "error", action=result.get("action"), result=result)
        return out

    def _from_choice(self, key: str, pending_id: Any, choice: Any, req: router.UnifiedRequest):
        with self.lock:
            pending = self._session(key)["pending"]
        if not pending or pending["id"] != pending_id:
            return {"state": "invalid", "error": "no pending clarification with this id", "version": VERSION}
        options = pending["decision"]["options"]
        if not isinstance(choice, int) or not 0 <= choice < len(options):
            return {"state": "invalid", "error": "choice out of range", "version": VERSION}
        opt = options[choice]
        return router.Decision("ready", opt["intent"], pending["decision"]["modality"], dict(opt["target"]),
                               req.mode or pending["decision"]["mode"], "C-clarified",
                               f"User chose: {opt['label']}")

    def _log(self, key: str, req: router.UnifiedRequest, decision: router.Decision, result: dict | None) -> None:
        with self.lock:
            self._session(key)["history"].append({
                "text": req.text[:200], "modality": decision.modality, "intent": decision.intent,
                "state": decision.state, "rule": decision.rule,
                "action": (result or {}).get("action"), "run_id": (result or {}).get("run_id"),
                "article_id": (result or {}).get("article_id")})

    # ---------------------------------------------------------------- dispatch (existing App methods only)
    def dispatch(self, d: router.Decision, req: router.UnifiedRequest, owner: str | None) -> dict[str, Any]:
        app, t, conv = self.app, d.target, req.conversation_id
        if d.intent == "check_claim":
            if conv:
                res = app.post_message(conv, {"text": t["text"], "mode": d.mode}, owner=owner)
                view = res["run"]
            else:
                view = app.start(t["text"], mode=d.mode, owner=owner)
            return {"action": "start_check", "ok": True, "new_task": True, "run_id": view["id"], "run": view}
        if d.intent == "record_answer":
            return {"action": f"record_answer:{t['answer']}", "ok": True, "new_task": False,
                    "answer": self.record_answer(t)}
        if d.intent in ("followup", "recheck"):
            ftype = t["followup_type"]
            if t.get("article_id"):
                view = app.article_followup(t["article_id"], t["candidate_id"], ftype, text=req.instruction_text,
                                            upload_id=t.get("upload_id"))
                return {"action": f"followup:{ftype}", "ok": True, "new_task": True, "run_id": view["id"],
                        "run": view, "article_id": None}
            if conv:
                res = app.post_message(conv, {"text": req.instruction_text, "followup": {
                    "type": ftype, "run_id": t["run_id"], "upload_id": t.get("upload_id")}}, owner=owner)
                view = res["run"]
            else:
                view = app.followup(t["run_id"], ftype, text=req.instruction_text, upload_id=t.get("upload_id"))
            return {"action": f"followup:{ftype}", "ok": True, "new_task": True, "run_id": view["id"], "run": view}
        if d.intent == "check_document":
            text, source_url, upload_id = self._document(t)
            view = app.article_view(app.articles.start_extract(
                text, source_url, upload_id, can_reuse=(lambda aid: app._mine("article", aid, owner))))
            return {"action": "extract_claims", "ok": True, "new_task": True, "article_id": view.get("id"), "article": view,
                    "next_step": "select claims, then POST /api/articles/<id>/check (existing article flow)"}
        if d.intent == "inspect_source":
            return {"action": "inspect_source", "ok": True, "new_task": False, "inspection": self._inspect(t)}
        raise ValueError(f"no dispatch for intent {d.intent}")

    def _document(self, t: Mapping[str, Any]) -> tuple[str, str | None, str | None]:
        if t.get("url"):
            fetched = self.app.fetch_article(t["url"])
            if not fetched.get("ok"):
                raise ValueError(f"could not read the page: {fetched.get('reason') or fetched.get('error') or 'fetch failed'}")
            return fetched["text"], fetched.get("final_url") or t["url"], None
        if t.get("upload_id"):
            doc = self.app.get_document(t["upload_id"])
            if doc is None or not str(doc.get("text") or "").strip():
                raise ValueError("the uploaded file has no readable text (or was not found)")
            return doc["text"], None, t["upload_id"]
        return t["text"], None, None

    def _inspect(self, t: Mapping[str, Any]) -> dict[str, Any]:
        note = "Inspection only: no verdict. A source-reliability rating is not implemented."
        if t.get("url"):
            f = self.app.fetch_article(t["url"])
            text = str(f.get("text") or "")
            return {"kind": "url", "ok": bool(f.get("ok")), "url": t["url"], "final_url": f.get("final_url"),
                    "http_status": f.get("http_status"), "fetched_at": f.get("fetched_at"),
                    "content_type": f.get("content_type"), "content_sha256": f.get("content_sha256"),
                    "truncated": f.get("truncated"), "paywall_suspected": f.get("paywall_suspected"),
                    "chars": len(text), "excerpt": text[:EXCERPT_CHARS],
                    "error": None if f.get("ok") else (f.get("reason") or f.get("error")), "note": note}
        import ingest_document

        doc = self.app.get_document(t["upload_id"])
        if doc is None:
            raise KeyError(t["upload_id"])
        summary = ingest_document.public_summary(doc)
        text = str(doc.get("text") or "")
        return {"kind": "upload", "ok": True, "summary": summary, "chars": len(text),
                "excerpt": text[:EXCERPT_CHARS], "authenticity_notice": ingest_document.AUTHENTICITY_NOTICE,
                "note": note}


    # ---------------------------------------------------------------- record answers (no model, no retrieval)
    RECORD_NOTE = "Answered from the saved record only: no model call, no new retrieval, no new task."

    def _record_view(self, t: Mapping[str, Any]) -> dict[str, Any]:
        if t.get("article_id"):
            article = self.app.article_view(self.app.articles.snapshot(t["article_id"]))
            for claim in article.get("claims") or []:
                if claim.get("candidate_id") == t["candidate_id"] and claim.get("verdict"):
                    return dict(claim, status="done", id=None)
            raise ValueError("this claim has no finished result yet")
        view = self.app.snapshot(t["run_id"])
        if view.get("status") != "done":
            raise ValueError(f"the check is {view.get('status')}; its record is not final")
        return view

    def record_answer(self, t: Mapping[str, Any]) -> dict[str, Any]:
        """One of ``intent_router.RECORD_ANSWERS`` built only from fields already in the record."""
        view = self._record_view(t)
        card = view.get("card") or {}
        assessment = view.get("assessment") or card.get("assessment") or {}
        kind = t["answer"]
        out: dict[str, Any] = {"answer_type": kind, "model_called": False, "new_retrieval": False,
                               "record": {k: t.get(k) for k in ("run_id", "article_id", "candidate_id") if t.get(k)},
                               "claim": view.get("claim"), "verdict": view.get("verdict"),
                               "verdict_label": view.get("verdict_label"), "offline": self.offline,
                               "note": self.RECORD_NOTE, "items": [], "text": ""}
        citations = list(view.get("citations") or [])
        if kind == "why":
            q6 = card.get("q6_rationale") or {}
            out["text"] = str(view.get("explanation") or q6.get("text") or "The record has no explanation text.")
            out["items"] = [{"label": "Rule", "value": assessment.get("rule")},
                            {"label": "Reason code", "value": assessment.get("reason_code")},
                            {"label": "Grounded in", "value": ", ".join(q6.get("grounded_in") or []) or None}]
        elif kind == "evidence":
            out["items"] = [{"quote": c.get("quote"), "title": c.get("title"), "url": c.get("url"),
                             "role": c.get("role_label") or c.get("role"), "cited": c.get("cited")} for c in citations]
            out["text"] = (f"{len(citations)} cited passage(s) in the record." if citations
                           else "The record cites no passage.")
        elif kind == "sources":
            authority = {p.get("url"): p.get("authority") for p in (card.get("q3_reliability") or {}).get("per_source") or []}
            out["items"] = [{"url": r.get("url"), "fetch_status": r.get("fetch_status"), "detail": r.get("detail"),
                             "role": r.get("role_label") or r.get("role"), "authority": authority.get(r.get("url"))}
                            for r in view.get("reads") or []]
            out["text"] = f"{len(out['items'])} page(s) were read for this check."
        elif kind == "uncertain":
            q4 = card.get("q4_contradiction") or {}
            items = [{"kind": u.get("kind"), "text": u.get("text")} for u in card.get("q5_uncertain") or []]
            items += [{"kind": "limitation", "text": x} for x in view.get("limitations") or []
                      if x not in [i["text"] for i in items]]
            items += [{"kind": "scope", "text": x} for x in view.get("scope") or []]
            if q4.get("note"):
                items.append({"kind": "counter_evidence", "text": q4["note"]})
            out["items"] = items
            out["text"] = f"{len(items)} open point(s) recorded."
        elif kind == "warning":
            out["items"] = citation_warnings(view)
            out["text"] = (f"{len(out['items'])} warning(s) on the citations." if out["items"]
                           else "No citation-quality warning is recorded for this result.")
        elif kind == "excerpt":
            out["items"] = [{"excerpt": c.get("excerpt") or c.get("quote"), "title": c.get("title"),
                             "url": c.get("url")} for c in citations]
            out["text"] = ("Raw excerpts exactly as stored in the record." if citations
                           else "The record stores no excerpt.")
        return out


def citation_warnings(view: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Display-only warnings already present in a record (audit L1/L2, P2/P3 citation quality, support scope)."""
    card = view.get("card") or {}
    a = view.get("assessment") or card.get("assessment") or {}
    out: list[dict[str, Any]] = []
    l1 = a.get("audit_l1") or {}
    for f in l1.get("failures") or []:
        out.append({"code": "audit_l1_failure", "source": "citation audit L1",
                    "message": "A cited passage is not an exact slice of a page read in this run.", "detail": f})
    l2 = a.get("audit_l2") or {}
    if l2.get("status") == "flagged":
        out.append({"code": "audit_l2_flag", "source": "citation audit L2 (lexical, not entailment)",
                    "message": "The cited text may not contain the names or numbers the verdict relies on.",
                    "detail": {"missing_numbers": l2.get("missing_numbers"), "missing_names": l2.get("missing_names"),
                               "reasons": l2.get("reasons")}})
    for w in (a.get("audit_warnings") or {}).get("warnings") or []:
        out.append({"code": w.get("code"), "source": "citation quality (display only)",
                    "message": w.get("message"), "detail": {k: v for k, v in w.items() if k not in ("code", "message")}})
    if view.get("only_input_article_support"):
        out.append({"code": "input_article_only", "source": "support scope",
                    "message": view.get("support_scope_label") or "Supported only by the input article itself.",
                    "detail": None})
    return out
