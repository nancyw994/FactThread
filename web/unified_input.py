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
    unsupported     -                   nothing is called; the missing capability is named
"""

from __future__ import annotations

import threading
import uuid
from typing import Any, Mapping

import intent_router as router

VERSION = "unified-input-1"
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

    def state(self, conversation_id: str | None) -> dict[str, Any]:
        key = conversation_id or DEFAULT_CONVERSATION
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
        key = req.conversation_id or DEFAULT_CONVERSATION
        # with auth on, another user's conversation / run / upload is reported as missing, never used
        if req.conversation_id and not self.app._mine("conversation", req.conversation_id, owner):
            raise KeyError(req.conversation_id)
        if req.target_run_id and not self.app._mine("run", req.target_run_id, owner):
            raise KeyError(req.target_run_id)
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
            return {"action": "start_check", "ok": True, "run_id": view["id"], "run": view}
        if d.intent in ("followup", "recheck"):
            ftype = t["followup_type"]
            if conv:
                res = app.post_message(conv, {"text": req.instruction_text, "followup": {
                    "type": ftype, "run_id": t["run_id"], "upload_id": t.get("upload_id")}}, owner=owner)
                view = res["run"]
            else:
                view = app.followup(t["run_id"], ftype, text=req.instruction_text, upload_id=t.get("upload_id"))
            return {"action": f"followup:{ftype}", "ok": True, "run_id": view["id"], "run": view}
        if d.intent == "check_document":
            text, source_url, upload_id = self._document(t)
            view = app.article_view(app.articles.start_extract(
                text, source_url, upload_id, can_reuse=(lambda aid: app._mine("article", aid, owner))))
            return {"action": "extract_claims", "ok": True, "article_id": view.get("id"), "article": view,
                    "next_step": "select claims, then POST /api/articles/<id>/check (existing article flow)"}
        if d.intent == "inspect_source":
            return {"action": "inspect_source", "ok": True, "inspection": self._inspect(t)}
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
