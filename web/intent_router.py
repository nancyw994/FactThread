"""M2 unified input: request schema and deterministic intent router (``intent-router-1``).

Three separate things:
    modality             what the user supplied: text, url, pdf, image (any combination) or none
    intent               what the user wants: check_claim, check_document, inspect_source, followup, recheck,
                         or ambiguous (ask, do nothing) / unknown (nothing usable)
    verification target  what exactly would be checked or inspected: a claim text, a document (pasted text, URL,
                         upload), a source (URL / upload), or an existing record (run id + follow-up type)

Pure and deterministic: rules + the existing conversation context, NO model call. On ambiguity the router returns
``needs_clarification`` with options; it never starts a job. An intent whose backend does not exist is returned as
``unsupported`` with the missing capability named, never approximated. Quick / Deep / Research modes pass through.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping

VERSION = "intent-router-2"
INTENTS = ("check_claim", "check_document", "inspect_source", "followup", "recheck", "ambiguous", "unknown",
           "record_answer")
OVERRIDABLE = ("check_claim", "check_document", "inspect_source", "followup", "recheck", "record_answer")
# Sprint 2: questions answered from the SAVED record only (no model call, no retrieval, no new task)
RECORD_ANSWERS = ("why", "evidence", "sources", "uncertain", "warning", "excerpt")
MODALITIES = ("text", "url", "pdf", "image")
MODES = ("quick", "deep", "research")
STATES = ("ready", "needs_clarification", "unsupported", "invalid")
# backend follow-up types that exist today (web/check_server.FOLLOWUPS)
FOLLOWUP_TYPES = ("compare_evidence", "find_primary_source", "challenge", "upload_evidence")

_URL = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
_SENT = re.compile(r"(?<=[.!?。！？])\s+")

# Instruction cues (English + Chinese). Order of evaluation is fixed in ``route``.
_CUES: dict[str, re.Pattern[str]] = {
    "recheck": re.compile(r"\b(?:re-?check|check (?:it |this |that )?again|re-?run|run (?:it )?again|update (?:the )?(?:check|result))\b"
                          r"|重新核查|再查一次|重新检查|再核查", re.I),
    "compare_evidence": re.compile(r"\bcompare (?:the )?(?:evidence|sources)\b|对比证据|比较证据", re.I),
    "find_primary_source": re.compile(r"\b(?:primary|original) source\b|原始来源|原始出处", re.I),
    "challenge": re.compile(r"\b(?:challenge|are you sure|i (?:don'?t|do not) (?:think|believe)|that'?s wrong|counter-?evidence)\b"
                            r"|质疑|不对吧|你确定", re.I),
    "upload_evidence": re.compile(r"\b(?:use (?:this|the) (?:file|document|pdf|image|upload) as evidence|as evidence)\b"
                                  r"|用(?:这个|上传的)?(?:文件|图片|文档)(?:作|当)证据", re.I),
    "ans_warning": re.compile(r"\b(?:explain|what does|why)\b.*\bwarning|\bwarning\b.*\bmean|解释(?:一下)?(?:这个)?警告|警告是什么", re.I),
    "ans_excerpt": re.compile(r"\b(?:show|see|give)\b.*\b(?:original|raw|source) (?:excerpt|quote|text|passage)|\boriginal excerpt\b|原文摘录|显示原文", re.I),
    "ans_uncertain": re.compile(r"\bwhat(?:'s| is| remains)? uncertain|\buncertaint(?:y|ies)\b|\bwhat (?:is|are) (?:still )?unknown\b|哪些不确定|不确定的", re.I),
    "ans_sources": re.compile(r"^\s*(?:show|list|which|what)\b.*\bsources?\b(?!.*\bprimary)|来源有哪些|显示来源|哪些来源", re.I),
    "ans_evidence": re.compile(r"^\s*(?:show|list|what(?:'s| is)?)\b.*\bevidence\b|证据是什么|显示证据|有什么证据", re.I),
    "explain": re.compile(r"^\s*(?:why|how do you know|explain|what does (?:this|that) mean)\b|为什么|怎么知道|解释一下", re.I),
    "inspect": re.compile(r"\b(?:inspect|who (?:published|wrote|owns)|is (?:this|the|it a) (?:source|site|website|page) (?:reliable|trustworthy)"
                          r"|what is this|summari[sz]e|tell me about (?:this|the) (?:source|site|page|document)|provenance)\b"
                          r"|来源可靠|谁发布|这是什么|检查来源|总结一下", re.I),
    "check": re.compile(r"\b(?:fact-?check|check|verify|is (?:this|it|that) (?:true|accurate|correct)|true or false|debunk)\b"
                        r"|核查|核实|是真的吗|真的假的|查证", re.I),
    "document_words": re.compile(r"\b(?:article|document|pdf|report|file|page|link|url|whole (?:page|text)|(?:all )?(?:the )?claims)\b|文章|文档|文件|网页|全文|所有论点", re.I),
}
MAX_TEXT = 4000
LONG_TEXT_CHARS = 600
DOC_SENTENCES = 4


@dataclass
class Attachment:
    upload_id: str
    kind: str                      # pdf | image
    filename: str = ""


@dataclass
class UnifiedRequest:
    """The one internal request shape for every input path."""
    text: str = ""
    urls: list[str] = field(default_factory=list)
    attachments: list[Attachment] = field(default_factory=list)
    mode: str | None = None                    # quick | deep | research | None (server default)
    intent_override: str | None = None         # explicit user choice (button / clarification answer)
    followup_type: str | None = None           # with intent_override == "followup"
    conversation_id: str | None = None
    target_run_id: str | None = None           # card the user is replying to, if any
    target_article_id: str | None = None       # or one checked claim of a document in this conversation
    target_candidate_id: str | None = None
    answer_type: str | None = None             # with intent_override == "record_answer"

    @property
    def instruction_text(self) -> str:
        """The text with URLs removed (what the user said about the material)."""
        return " ".join(_URL.sub(" ", self.text).split())

    @property
    def modality(self) -> list[str]:
        out = []
        if self.instruction_text:
            out.append("text")
        if self.urls:
            out.append("url")
        for a in self.attachments:
            if a.kind not in out:
                out.append(a.kind)
        return out


def parse_request(payload: Mapping[str, Any]) -> UnifiedRequest:
    """Validate a client payload into a ``UnifiedRequest``. Raises ValueError with a short reason."""
    if not isinstance(payload, Mapping):
        raise ValueError("request must be an object")
    text = str(payload.get("text") or "").strip()
    if len(text) > MAX_TEXT:
        raise ValueError("text too long")
    urls = [u.rstrip(".,;:") for u in _URL.findall(text)]
    for extra in payload.get("urls") or []:
        if not (isinstance(extra, str) and _URL.fullmatch(extra.strip())):
            raise ValueError("urls must be http(s) URLs")
        if extra.strip() not in urls:
            urls.append(extra.strip())
    attachments = []
    for item in payload.get("attachments") or []:
        if not isinstance(item, Mapping):
            raise ValueError("attachment must be an object")
        uid, kind = str(item.get("upload_id") or ""), str(item.get("kind") or "")
        if not re.fullmatch(r"[0-9a-f]{16}", uid):
            raise ValueError("attachment needs an upload_id")
        if kind not in ("pdf", "image"):
            raise ValueError("attachment kind must be pdf or image")
        attachments.append(Attachment(uid, kind, str(item.get("filename") or "")[:200]))
    mode = payload.get("mode")
    if mode not in (None, "") and str(mode).lower() not in MODES:
        raise ValueError("mode must be quick, deep or research")
    override = payload.get("intent")
    if override not in (None, "") and override not in OVERRIDABLE:
        raise ValueError("unknown intent")
    ftype = payload.get("followup_type")
    if ftype not in (None, "") and ftype not in FOLLOWUP_TYPES:
        raise ValueError("unknown follow-up type")
    answer = payload.get("answer_type")
    if answer not in (None, "") and answer not in RECORD_ANSWERS:
        raise ValueError("unknown answer type")
    article, candidate = str(payload.get("target_article_id") or ""), str(payload.get("target_candidate_id") or "")
    if (article and not re.fullmatch(r"[0-9a-f]{8,32}", article)) or (candidate and not re.fullmatch(r"c\d{1,4}", candidate)):
        raise ValueError("bad article target")
    return UnifiedRequest(text=text, urls=urls, attachments=attachments,
                          mode=str(mode).lower() if mode else None, intent_override=override or None,
                          followup_type=ftype or None,
                          conversation_id=str(payload.get("conversation_id") or "") or None,
                          target_run_id=str(payload.get("target_run_id") or "") or None,
                          target_article_id=article or None, target_candidate_id=(candidate or None) if article else None,
                          answer_type=answer or None)


@dataclass
class Decision:
    state: str                     # ready | needs_clarification | unsupported | invalid
    intent: str
    modality: list[str]
    target: dict[str, Any]
    mode: str | None
    rule: str                      # which rule fired (for audit and tests)
    reason: str
    options: list[dict[str, Any]] = field(default_factory=list)   # clarification choices
    capability: str | None = None  # the missing backend capability when unsupported
    version: str = VERSION

    def public(self) -> dict[str, Any]:
        return asdict(self)


def _sentences(text: str) -> int:
    return len([s for s in _SENT.split(text.strip()) if s.strip()]) if text.strip() else 0


def _cue(name: str, text: str) -> bool:
    return bool(_CUES[name].search(text))


def _followup_type(text: str, has_upload: bool) -> str | None:
    for name in ("compare_evidence", "find_primary_source", "challenge"):
        if _cue(name, text):
            return name
    if has_upload and _cue("upload_evidence", text):
        return "upload_evidence"
    return None


def _answer_type(text: str) -> str | None:
    """Questions about the saved record (Sprint 2). Specific cues first; a bare 'why' last."""
    for name in ("warning", "excerpt", "uncertain", "sources", "evidence"):
        if _cue("ans_" + name, text):
            return name
    if _cue("explain", text):
        return "why"
    return None


def _record_target(req: UnifiedRequest, run_id: str | None) -> dict[str, Any] | None:
    if req.target_article_id and req.target_candidate_id:
        return {"kind": "record", "article_id": req.target_article_id, "candidate_id": req.target_candidate_id}
    if run_id:
        return {"kind": "record", "run_id": run_id}
    return None


def _material(req: UnifiedRequest) -> dict[str, Any]:
    if req.attachments:
        a = req.attachments[0]
        return {"kind": "upload", "upload_id": a.upload_id, "upload_kind": a.kind, "filename": a.filename}
    if req.urls:
        return {"kind": "url", "url": req.urls[0]}
    return {"kind": "text", "text": req.instruction_text}


def _opt(intent: str, label: str, target: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"intent": intent, "label": label, "target": target, **extra}


def route(req: UnifiedRequest, context: Mapping[str, Any] | None = None) -> Decision:
    """``context`` (from existing state, optional): active_run_id, active_run_status (running|done|...),
    active_run_kind (check|followup|article_claim), active_claim, active_article_id."""
    ctx = dict(context or {})
    text = req.instruction_text
    modality = req.modality
    run_id = req.target_run_id or ctx.get("active_run_id")
    record = _record_target(req, run_id)
    run_running = ctx.get("active_run_status") in ("running", "cancelling") and not req.target_article_id
    has_new_material = bool(req.urls or req.attachments)
    has_upload = bool(req.attachments)

    def D(state, intent, target, rule, reason, **kw) -> Decision:
        return Decision(state, intent, modality, target, req.mode, rule, reason, **kw)

    if len(req.urls) + len(req.attachments) > 1:
        return D("unsupported", "unknown", {}, "R0-multi-material",
                 "More than one URL/file in one message.", capability="multi_material_requests")
    # ---------------------------------------------------------------- explicit choice (button / clarification)
    if req.intent_override:
        return _explicit(req, ctx, D)
    if not modality:
        return D("invalid", "unknown", {}, "R1-empty", "Nothing to check.")
    # ---------------------------------------------------------------- about an existing record
    if record and not req.urls:
        answer = None if has_upload else _answer_type(text)
        if answer and len(text) < 120:
            if run_running and not req.target_article_id:
                return D("unsupported", "record_answer", dict(record, answer=answer), "R2a-record-running",
                         "The check is still running; its record is not final yet.", capability="answer_while_running")
            return D("ready", "record_answer", dict(record, answer=answer), "R2a-record-answer",
                     f"Question about the saved record ({answer}): answered from the record, no model call, "
                     "no new retrieval.",
                     options=[_opt("recheck", "Recheck with fresh retrieval (new task)",
                                   dict(record, followup_type="recheck")),
                              _opt("followup", "Challenge the verdict (new counter-search task)",
                                   dict(record, followup_type="challenge"))])
    if record and not req.urls:
        if _cue("recheck", text) and not has_upload:
            if run_running:
                return D("unsupported", "recheck", dict(record), "R2-recheck-running",
                         "The check is still running; wait or cancel it first.", capability="recheck_while_running")
            return D("ready", "recheck", dict(record, followup_type="recheck"),
                     "R2-recheck", "Recheck words with an active check: run it again with fresh retrieval.")
        ftype = _followup_type(text, has_upload)
        if ftype:
            return D("ready", "followup", dict(record, followup_type=ftype,
                                               **({"upload_id": req.attachments[0].upload_id} if has_upload else {})),
                     "R3-followup", f"Follow-up cue for the active check ({ftype}).")
        if _cue("explain", text) and not has_new_material:
            return D("unsupported", "followup", dict(record, followup_type="explain"),
                     "R3-explain", "A free-form 'why' answer is not a backend follow-up; the card's six-question "
                     "analysis already shows the reasoning.", capability="free_text_explanation_followup",
                     options=[_opt("followup", "Challenge the verdict (new counter-search)",
                                   dict(record, followup_type="challenge")),
                              _opt("followup", "Compare the evidence",
                                   dict(record, followup_type="compare_evidence"))])
    elif not record and not has_new_material and len(text) < 120 and (
            _cue("recheck", text) or _answer_type(text) or _followup_type(text, has_upload)):
        return D("needs_clarification", "ambiguous", {}, "R4-followup-without-record",
                 "This looks like a follow-up, but there is no earlier check in this conversation.",
                 options=[_opt("check_claim", "Check this text as a claim", {"kind": "claim", "text": text})])
    # ---------------------------------------------------------------- URL or file
    if has_new_material:
        material = _material(req)
        wants_inspect, wants_check = _cue("inspect", text), _cue("check", text)
        if has_upload and record and _cue("upload_evidence", text):
            return D("ready", "followup", dict(record, followup_type="upload_evidence",
                                               upload_id=material["upload_id"]),
                     "R5-upload-as-evidence", "Use the uploaded file as evidence for the active check.")
        claim_text = re.sub(_CUES["check"], " ", text)
        claim_text = " ".join(re.sub(_CUES["document_words"], " ", claim_text).split()).strip(" :,-?")
        if wants_inspect and not wants_check:
            return D("ready", "inspect_source", {"kind": "source", **material}, "R6-inspect",
                     "Inspect words with a URL/file: show what was fetched or read and its provenance; no verdict.")
        if wants_check and len(claim_text.split()) >= 5 and not _cue("document_words", text):
            return D("unsupported", "check_claim", {"kind": "claim_with_source", "text": claim_text, **material},
                     "R7-claim-against-given-source",
                     "Checking one claim against only the supplied URL/file is not exposed by the server API.",
                     capability="claim_against_supplied_source",
                     options=[_opt("check_claim", "Check the claim with normal retrieval", {"kind": "claim", "text": claim_text}),
                              _opt("check_document", "Check the claims in this document", {"kind": "document", **material})])
        if wants_check or _cue("document_words", text):
            return D("ready", "check_document", {"kind": "document", **material}, "R8-check-document",
                     "Check words with a URL/file: extract its claims for selection, then check the selected ones.")
        # Sprint 2: a bare URL/file gets a default suggestion ("Check this article"), still only started on a click
        bare = not text
        check_label = ("Check this article" if material["kind"] == "url" else "Check this document") if bare \
            else "Check the claims in it"
        return D("needs_clarification", "ambiguous", {"kind": "material", **material}, "R9-material-no-instruction",
                 ("Suggested: check the claims in this " + ("article" if material["kind"] == "url" else "document")
                  + " (extract them, then choose which to verify)." if bare else
                  "A URL/file without an instruction: check its claims or only inspect the source?"),
                 options=[_opt("check_document", check_label, {"kind": "document", **material}, default=bare),
                          _opt("inspect_source", "Only inspect the source", {"kind": "source", **material},
                               default=False)])
    # ---------------------------------------------------------------- text only
    n = _sentences(text)
    if n >= DOC_SENTENCES or len(text) > LONG_TEXT_CHARS:
        return D("ready", "check_document", {"kind": "document", "text": text}, "R10-long-text",
                 f"Long text ({n} sentences): extract its claims for selection.")
    if n >= 2:
        return D("needs_clarification", "ambiguous", {"kind": "text", "text": text}, "R11-few-sentences",
                 f"{n} sentences: check them as one claim, or extract separate claims?",
                 options=[_opt("check_claim", "Check as one claim", {"kind": "claim", "text": text}),
                          _opt("check_document", "Extract separate claims", {"kind": "document", "text": text})])
    claim = " ".join(re.sub(r"^\s*(?:please\s+)?(?:fact-?check|check|verify)\s*(?:this|that)?\s*:?\s*", "", text, flags=re.I).split())
    if len(claim.split()) < 3:
        return D("needs_clarification", "ambiguous", {"kind": "text", "text": text}, "R12-too-short",
                 "Too short to be a checkable claim; please state the claim in a sentence.")
    return D("ready", "check_claim", {"kind": "claim", "text": claim}, "R13-single-claim", "One sentence: check it as a claim.")


def _explicit(req: UnifiedRequest, ctx: Mapping[str, Any], D) -> Decision:
    intent = req.intent_override
    run_id = req.target_run_id or ctx.get("active_run_id")
    record = _record_target(req, run_id)
    material = _material(req) if (req.urls or req.attachments) else None
    text = req.instruction_text
    if intent == "check_claim":
        if not text:
            return D("invalid", intent, {}, "X-check-claim-empty", "No claim text.")
        if material:
            return D("unsupported", intent, {"kind": "claim_with_source", "text": text, **material}, "X-claim-source",
                     "Checking one claim against only the supplied URL/file is not exposed by the server API.",
                     capability="claim_against_supplied_source")
        return D("ready", intent, {"kind": "claim", "text": text}, "X-check-claim", "Explicit choice.")
    if intent == "check_document":
        target = {"kind": "document", **material} if material else {"kind": "document", "text": text}
        if not material and not text:
            return D("invalid", intent, {}, "X-doc-empty", "No document.")
        return D("ready", intent, target, "X-check-document", "Explicit choice.")
    if intent == "inspect_source":
        if not material:
            return D("unsupported", intent, {"kind": "source", "text": text}, "X-inspect-text",
                     "Inspecting pasted text as a source has no backend (no URL or file to read).",
                     capability="inspect_pasted_text")
        return D("ready", intent, {"kind": "source", **material}, "X-inspect", "Explicit choice.")
    if not record:
        return D("invalid", intent, {}, "X-no-record", "No earlier check to refer to.")
    if intent == "record_answer":
        answer = req.answer_type or _answer_type(text)
        if answer is None:
            return D("invalid", intent, {}, "X-answer-type", f"Choose one of: {', '.join(RECORD_ANSWERS)}.")
        return D("ready", intent, dict(record, answer=answer), "X-record-answer",
                 "Explicit choice: answered from the saved record, no model call.")
    if intent == "recheck":
        return D("ready", intent, dict(record, followup_type="recheck"), "X-recheck", "Explicit choice.")
    ftype = req.followup_type or _followup_type(text, bool(req.attachments))
    if ftype is None:
        return D("unsupported", intent, dict(record, followup_type=None), "X-followup-type",
                 "Choose a follow-up type: compare_evidence, find_primary_source, challenge, upload_evidence.",
                 capability="free_text_explanation_followup")
    if ftype == "upload_evidence" and not req.attachments:
        return D("invalid", intent, {}, "X-upload-missing", "Attach the file to use as evidence.")
    target = dict(record, followup_type=ftype)
    if req.attachments:
        target["upload_id"] = req.attachments[0].upload_id
    return D("ready", intent, target, "X-followup", "Explicit choice.")
