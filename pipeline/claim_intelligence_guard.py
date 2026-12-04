"""Deterministic guardrails for CIE model plans (LLM-first; t195u boundaries, t197u minimal correction).

Hard rejection (whole plan -> baseline) only for demonstrable structural / execution violations: reply not an object,
claim_id mismatch, primary object type outside the schema, no usable question, no primary question left for T0
(and, in plan_claims, unparsable / truncated / failed requests). Provenance violations are handled per field: a
question with an ungrounded number is dropped; a question or evidence item that is the checked document by identity
becomes an input-fidelity step / input_source; a judgment that is structurally broken (missing condition, ungrounded
number, references outside T0) or rests on the checked document by identity is replaced by the baseline template.

The original claim is application data (item["claim"]); the model's copy is never used, only compared.

Everything semantic (object type vs the claim's wording, inferred attribution, speaker conflicts, scope / figures not
named, speakers named in the judgment) is NOT rejected and NOT rewritten: it is recorded as guard["unresolved"]
(material issues gate a decisive verdict, see plan["verdict_gate"]) or guard["risks"] (warnings). Neither is evidence
that the plan is correct; the guard performs no semantic review."""
from __future__ import annotations

import json
import re
from typing import Any, Mapping

import claim_intelligence as ci

_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2212"), "-")
_SPACES = dict.fromkeys(map(ord, "\u00a0\u202f\u2009\u2007"), " ")
_STOP = set("the a an of to in on for and or by with from that this was were is are be as at it its their his her "
            "than which who what does did do how whether".split())
_NUM = re.compile(r"(?<![\w.])[-+]?\d[\d,]*(?:\.\d+)?")
_STAT_CTX = re.compile(r"confiden|\bCI\b|significan|p-?value|p\s*[<=>]|alpha|interval|power", re.I)
_STAT_CONVENTIONS = {"90", "95", "99", "0.05", "0.01", "0.001", "0.1", "80"}
_PRIMARY_WORDS = re.compile(r"\b(study|paper|journal|results?|data|table|methods|transcript|video|recording|audio|official|"
                            r"decision text|filing|record)\b", re.I)
_QID = re.compile(r"\bQ\d+\b|\bR\d+\b")


def norm(s: Any) -> str:
    s = str(s or "").translate(_DASHES).translate(_SPACES)
    s = s.replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'").replace("\u2026", "...")
    return re.sub(r"\s+", " ", s).strip()


def _words(s: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9][a-z0-9'%.-]*", norm(s).lower()) if w not in _STOP and len(w) > 2]


def _nums(s: str) -> set[str]:
    return {n.replace(",", "").lstrip("+").rstrip(".") for n in _NUM.findall(norm(s))}


def parse(content: Any) -> tuple[dict | None, str | None]:
    if not isinstance(content, str) or not content.strip():
        return None, "empty_reply"
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
    try:
        o = json.loads(s)
    except json.JSONDecodeError as e:
        return None, f"json_error:{e.msg}"
    if not isinstance(o, dict) or not isinstance(o.get("plans"), list):
        return None, "schema_mismatch"
    return o, None


# ------------------------------------------------------------------------------------------------ spans
def anchor(span: str, claim: str) -> tuple[str | None, str]:
    """-> (claim substring, how): verbatim | ellipsis | paraphrase | None."""
    sp, cl = norm(span).strip(' "'), norm(claim)
    if not sp:
        return None, "empty"
    if sp in cl:
        return sp, "verbatim"
    parts = [p.strip(' ,"') for p in re.split(r"\.\.\.|…", sp) if p.strip(' ,"')]
    if len(parts) > 1:
        pos, ok = 0, True
        for p in parts:
            i = cl.find(p, pos)
            if i < 0:
                ok = False
                break
            pos = i + len(p)
        if ok:
            start = cl.find(parts[0])
            return cl[start:pos], "ellipsis"
    sw, cw = _words(sp), cl.lower()
    hits = [w for w in sw if w in cw]
    if sw and len(hits) / len(sw) >= 0.6 and len(hits) >= 2:
        pos = sorted((cw.find(w), cw.find(w) + len(w)) for w in hits)
        return cl[pos[0][0]:pos[-1][1]], "paraphrase"
    return None, "unanchored"


# ------------------------------------------------------------------------------------------------ numbers
def derived_ok(n: str, claim_nums: set[str]) -> bool:
    try:
        x = float(n)
    except ValueError:
        return False
    vals = []
    for c in claim_nums:
        try:
            vals.append(float(c))
        except ValueError:
            pass
    cands = set()
    for v in vals:
        cands |= {v, v / 100, 1 + v / 100, 1 - v / 100, v * 2, v / 2, 100 - v}   # x%, ratio, relative risk up/down
    for a in vals:
        for b in vals:
            cands |= {a - b, b - a, a + b}
    return any(abs(x - c) <= max(0.051, abs(c) * 0.02) for c in cands)


def classify_numbers(text: str, grounded: set[str], claim_nums: set[str]) -> list[dict[str, str]]:
    out = []
    t = norm(text)
    for m in _NUM.finditer(t):
        n = m.group(0).replace(",", "").lstrip("+").rstrip(".")
        if n in grounded:
            continue
        window = t[max(0, m.start() - 40): m.end() + 25]
        if n in _STAT_CONVENTIONS and _STAT_CTX.search(window):
            out.append({"value": n, "class": "statistical_requirement"})
        elif n.isdigit() and int(n) <= 10 and not re.search(r"[≥≤<>]|magnitude|threshold|at least", window):
            continue
        elif derived_ok(n, claim_nums):
            out.append({"value": n, "class": "derived"})
        else:
            out.append({"value": n, "class": "invented"})
    return out


# ------------------------------------------------------------------------------------------------ v1 adapter (t192u replay)
def adapt_v1(p: Mapping[str, Any], claim: str) -> dict[str, Any]:
    """cie-plan-1 (t191u/t192u) -> cie-plan-2 model shape. Pure renaming; no content is added or judged."""
    intent = p.get("intent") or {}
    vo = intent.get("verdict_object")
    otype = ("quotation" if ci._QUOTE_OPEN.match(claim) else "source_statement") if vo == "source_statement" else "world_fact"
    j = dict(p.get("judgment") or {})
    mis = j.pop("misleading_diagnostic", None) or {}
    st = {"resolved_from_metadata": "resolved"}
    return {"claim_id": p.get("claim_id"), "original_claim": p.get("original_claim"),
            "primary": {"object_type": otype, "speaker": intent.get("asserted_by"), "proposition": intent.get("summary"),
                        "judgment": {k: j.get(k) for k in ("supported_if", "refuted_if", "insufficient_evidence_if")},
                        "_extra_judgment_keys": [k for k in j if k not in ("supported_if", "refuted_if", "insufficient_evidence_if")]},
            "further": [],
            "grounding": {"claim_facts": [], "assumptions": list(p.get("implicit_premises") or []),
                          "context_inferences": [{"ref": c.get("ref"), "resolved_to": c.get("resolved_to"),
                                                  "status": st.get(c.get("status"), c.get("status")),
                                                  "passage_id": c.get("passage_id"), "quote": c.get("quote")}
                                                 for c in p.get("context") or []]},
            "ambiguities": p.get("ambiguities") or [],
            "questions": [{"id": q.get("id"), "role": "further" if q.get("necessity") == "optional" else "primary",
                           "kind": q.get("kind"), "question": q.get("question"),
                           "serves": q.get("serves_spans") or [], "depends_on": q.get("depends_on") or [],
                           "evidence": {"primary": (q.get("evidence") or {}).get("primary_sources") or [],
                                        "corroborating": [], "counter": [x for x in [(q.get("evidence") or {}).get("refutes_if")] if x]}}
                          for q in p.get("questions") or [] if isinstance(q, dict)],
            "misleading": {"risk": mis.get("risk"), "conditions": mis.get("conditions")},
            "tier": {"lookup": "simple", "multi-part": "multi_part"}.get((p.get("complexity") or {}).get("tier"),
                                                                        (p.get("complexity") or {}).get("tier"))}


# ------------------------------------------------------------------------------------------------ identity
# The payload defines exactly one input document (its title/publisher/date) and its passages (ids P…); the prompt
# names it "the article being checked". References to it are recognised by those identities, not by genre words
# such as "press release" or "study".
_PROTOCOL_INPUT = re.compile(r"\b(?:the|this|that|same) (?:checked |input )?(?:article|passages?)\b|\bpassages?\s+P\d+\b|"
                             r"\binput (?:source|document|text)\b", re.I)
_NAME = re.compile(r"\b[A-Z][a-z]+(?:\s+(?:[A-Z]\.|[A-Z][a-z]+|Jr\.?|Sr\.?)){1,4}")
_GENERIC_SPEAKER = re.compile(r"^(?:the\s+)?(?:quoted |unnamed |named )?(?:speaker|source|person|official|author)s?\b|"
                              r"\b(unspecified|unknown|author of the claim|not stated|n/?a)\b", re.I)


def input_identity(item: Mapping[str, Any]) -> dict[str, Any]:
    doc = item.get("document") or {}
    return {"passage_ids": {p["id"] for p in item.get("passages") or []},
            "title": norm(doc.get("title")).lower() if len(norm(doc.get("title"))) >= 12 else None,
            "url": norm(doc.get("url")).lower() or None, "source_id": norm(doc.get("source_id")).lower() or None,
            "publisher_keys": set(ci.speaker_keys(doc.get("publisher"))),
            "publisher_acronyms": {w.lower() for w in re.findall(r"\b[A-Z]{3,}\b", str(doc.get("publisher") or ""))}}


def refers_to_input(text: str, ident: Mapping[str, Any]) -> str | None:
    """'id' | 'protocol' | 'title' | 'url' when the text names the checked document; None otherwise."""
    t = norm(text)
    tl = t.lower()
    if any(re.search(rf"\b{re.escape(pid)}\b", t) for pid in ident["passage_ids"]):
        return "id"
    if ident["url"] and ident["url"] in tl:
        return "url"
    if ident["source_id"] and ident["source_id"] in tl:
        return "source_id"
    if ident["title"] and ident["title"] in tl:
        return "title"
    if _PROTOCOL_INPUT.search(t):
        return "protocol"
    return None


def names_publisher_only(text: str, ident: Mapping[str, Any]) -> bool:
    """The text names the input's publisher (full name, or its acronym) but not the document itself: the identity is
    open (the publisher may have issued other records), so this only produces a risk note."""
    keys, words = ident["publisher_keys"], set(ci.speaker_keys(text))
    acr = ident.get("publisher_acronyms") or set()
    if _PRIMARY_WORDS.search(norm(text)):   # names its own record (study, data, transcript...): no note
        return False
    return bool(keys) and (keys <= words or bool(acr & words))


def resolve_speaker(s: Mapping[str, Any], model_speaker: Any, claim: str, sent: str) -> tuple[str | None, str, list[str]]:
    """Claim attribution wins; else the model's speaker if its name occurs in the claim or sent context; else none.
    Nothing is guessed."""
    risks = []
    det = (s.get("attribution") or {}).get("speaker")
    ms = re.sub(r"\s*\([^)]*\)", "", norm(model_speaker)).strip(" ,;") or None
    if ms and _GENERIC_SPEAKER.search(ms):
        ms = None
    if det:
        if ms and ci.speaker_keys(ms) and not set(ci.speaker_keys(ms)) & set(ci.speaker_keys(det)):
            risks.append(f"speaker_conflict(model={ms!r}, claim={det!r}); claim text kept")
        return det, "claim_text", risks
    if ms:
        keys = ci.speaker_keys(ms)
        found = [k for k in keys if k in (sent + " " + claim).lower()]
        if keys and len(found) * 2 >= len(keys):
            return ms, "context", risks
        risks.append(f"model_speaker_not_grounded({ms!r}); left unresolved")
    return None, "unresolved", risks


def outcome(g: Mapping[str, Any]) -> str:
    """raw_accepted | repaired (integrity/grounding fixes, model content kept) | partial_fallback (a model field
    dropped or replaced by the baseline) | baseline_fallback (whole plan replaced)."""
    if g.get("fallback") == "baseline":
        return "baseline_fallback"
    if g.get("dropped") or any(r.startswith("judgment_replaced") for r in g.get("repairs") or []):
        return "partial_fallback"
    return "repaired" if g.get("repairs") else "raw_accepted"


# ------------------------------------------------------------------------------------------------ validate
def validate(raw: Mapping[str, Any], item: Mapping[str, Any], s: Mapping[str, Any] | None = None,
             effort: str | None = None) -> dict[str, Any]:
    claim = item["claim"]
    s = s or ci.signals(claim)
    g = {"repairs": [], "dropped": [], "risks": [], "unresolved": [], "fallback": "none", "notes": []}

    def issue(code, detail, material=True):
        g["unresolved"].append({"code": code, "detail": detail, "material": material})
    passages = {p["id"]: norm(p["text"]) for p in item.get("passages") or []}
    doc = item.get("document") or {}
    sent = " ".join(passages.values()) + " " + norm(" ".join(str(v) for v in doc.values() if v))
    ident = input_identity(item)
    claim_nums = _nums(claim)
    grounded = claim_nums | _nums(sent)

    grounded_speaker: list = [None, None]

    def baseline(reason, **extra):
        plan = ci.rule_plan(item, s, status="baseline_fallback", reason=reason, risks=g["risks"],
                            speaker=grounded_speaker[0], speaker_basis=grounded_speaker[1])
        plan["guard"].update({"dropped": list(g["dropped"]), "unresolved": list(g["unresolved"]), **extra})
        return plan

    if not isinstance(raw, Mapping):
        return baseline("plan_not_object")
    if raw.get("claim_id") != item["claim_id"]:
        return baseline("claim_id_mismatch")
    copy = norm(raw.get("original_claim"))
    if copy != norm(claim):   # the claim itself is application data; the model copy is only compared, never used
        same_words = re.findall(r"\w+", copy.lower()) == re.findall(r"\w+", norm(claim).lower())
        issue("model_claim_copy_differs", {"model_copy": raw.get("original_claim"), "punctuation_only": same_words},
              material=not same_words)
    prim = dict(raw.get("primary") or {})
    otype = prim.get("object_type")
    if otype not in ci.OBJECT_TYPES:
        return baseline("primary_target_missing")
    qs_raw = [dict(q) for q in raw.get("questions") or [] if isinstance(q, Mapping) and q.get("question")]
    if not qs_raw:
        return baseline("no_questions")
    # source grounding of the target: the claim's own explicit attribution / quote marks must not be dropped
    if otype not in s["expected_object_types"]:
        issue("object_type_differs_from_claim_wording", {"model": otype, "claim_text_suggests": list(s["expected_object_types"][:2])})
    statement = otype in ci._STATEMENT_TYPES
    speaker, speaker_basis, sp_risks = resolve_speaker(s, prim.get("speaker"), claim, sent) if statement else (None, "not_applicable", [])
    for r in sp_risks:
        issue("speaker_" + r.split("(")[0], r)
    if statement and not (s.get("attribution") or {}).get("speaker"):
        issue("attribution_not_in_claim_text", {"speaker": speaker, "basis": speaker_basis,
                                                "note": "the claim text names no source; the statement framing is the model's"})
    if speaker:
        grounded_speaker[:] = [speaker, speaker_basis]

    # grounding: context inferences must quote the sent text; otherwise they become assumptions
    gr = raw.get("grounding") or {}
    ctx, assumptions = [], list(gr.get("assumptions") or [])
    for c in gr.get("context_inferences") or []:
        qt = norm(c.get("quote"))
        if qt and qt.strip('"') and (qt in sent or qt.strip('"') in sent or qt in norm(claim)):
            ctx.append({k: c.get(k) for k in ("ref", "resolved_to", "status", "passage_id", "quote")})
            if c.get("status") == "inference":
                grounded |= _nums(c.get("resolved_to") or "")
        elif c.get("status") in ("resolved", "inference") and c.get("resolved_to"):
            assumptions.append(f"unquoted context: {c.get('ref')} -> {c.get('resolved_to')}")
            g["repairs"].append(f"context_unquoted_to_assumption:{c.get('ref')}")
        elif c.get("status") == "unresolved":
            ctx.append({"ref": c.get("ref"), "status": "unresolved"})

    # optional targets from the model's further objects
    further_raw = [f for f in raw.get("further") or [] if isinstance(f, Mapping)]
    opt_of = {}
    for n, f in enumerate(further_raw, 1):
        for qid in f.get("question_ids") or []:
            opt_of.setdefault(str(qid), f"T{n}")

    kept = []
    for q in qs_raw:
        qid = str(q.get("id"))
        text = norm(q["question"])
        role = q.get("role") if q.get("role") in ("primary", "further") else "primary"
        kind = q.get("kind") if q.get("kind") in ("literal", "implied", "context") else "implied"
        purpose = None
        if kind == "context":
            role, purpose = "context", "context_resolution"
        else:
            how = refers_to_input(text, ident)
            if how:   # asks what the checked document itself says: an input-fidelity step, never verdict evidence
                g["repairs"].append(f"{qid}:input_reference({how})_to_context_step" + ("(was_primary)" if role == "primary" else ""))
                role, kind, purpose = "context", "context", "input_fidelity"
            if not how and names_publisher_only(text, ident):
                g["risks"].append(f"{qid}:may_ask_about_input_document(publisher named, identity not established)")
        bad = [c["value"] for c in classify_numbers(text, grounded, claim_nums) if c["class"] == "invented"]
        if bad:
            g["dropped"].append(f"{qid}:ungrounded_number:{bad}")
            continue
        for qs in re.findall(r'"([^"]{20,})"', text):
            if anchor(qs, claim)[1] == "verbatim" and len(_words(qs)) >= 0.6 * len(_words(claim)) and otype != "quotation":
                g["risks"].append(f"{qid}:asks_for_the_claim_wording_itself")
        serves = []
        for sp in q.get("serves") or []:
            got, how = anchor(sp, claim)
            if got:
                serves.append(got)
                if how != "verbatim":
                    g["repairs"].append(f"{qid}:span_{how}")
            else:
                g["repairs"].append(f"{qid}:unanchored_span_removed")
        if not serves and role != "context" and kind == "literal":
            kind = "implied"
            g["notes"].append(f"{qid}:literal_without_claim_span_marked_implied")
        ev = q.get("evidence") or {}
        prim_src, input_src = [], []
        for e in ev.get("primary") or []:
            if refers_to_input(e, ident):
                input_src.append(e)
            else:
                prim_src.append(e)
                if names_publisher_only(e, ident):
                    g["risks"].append(f"{qid}:evidence_names_input_publisher({e!r}); identity not established, kept")
        if input_src and role != "context":
            g["repairs"].append(f"{qid}:input_source_evidence_by_identity:{len(input_src)}")
        if role == "context":
            prim_src, input_src = [], input_src + prim_src
        elif not prim_src:
            g["risks"].append(f"{qid}:no_primary_evidence_named")
        tid = ci.PRIMARY_TARGET if role in ("primary", "context") else opt_of.get(qid, "T_opt")
        kept.append({"id": qid, "target_id": tid, "role": role, "kind": kind, **({"purpose": purpose} if purpose else {}),
                     "question": q["question"], "serves": serves, "depends_on": [str(d) for d in q.get("depends_on") or []],
                     "origin": "llm",
                     "evidence": {"primary": prim_src, "corroborating": [] if role == "context" else list(ev.get("corroborating") or []),
                                  "counter": [] if role == "context" else list(ev.get("counter") or []), "input_source": input_src}})

    # integrity: references and dependency graph (any legal order; only cycle edges are cut)
    ids = {q["id"] for q in kept}
    for q in kept:
        unknown = [d for d in q["depends_on"] if d not in ids or d == q["id"]]
        if unknown:
            q["depends_on"] = [d for d in q["depends_on"] if d not in unknown]
            g["repairs"].append(f"{q['id']}:dropped_unknown_deps:{unknown}")
    for q in kept:
        for d in list(q["depends_on"]):
            if _reaches(kept, d, q["id"]):
                q["depends_on"].remove(d)
                g["repairs"].append(f"{q['id']}:cycle_edge_removed:{d}")

    if not [q for q in kept if q["role"] == "primary"]:
        return baseline("no_primary_question_for_target")

    # budget (runtime constraint): primary first
    cap = ci.BUDGET[s["tier"]][2] + len([q for q in kept if q["role"] == "context"])
    if len(kept) > cap:
        order = sorted(kept, key=lambda q: (q["role"] != "primary", q["kind"] != "literal"))
        drop = {q["id"] for q in order[cap:]}
        g["dropped"] += [f"{i}:over_budget" for i in drop]
        kept = [q for q in kept if q["id"] not in drop]
        for q in kept:
            q["depends_on"] = [d for d in q["depends_on"] if d not in drop]

    pids = [q["id"] for q in kept if q["role"] == "primary"]
    pin = norm(" ".join(sp for q in kept if q["role"] == "primary" for sp in q["serves"]) + " " +
               " ".join(q["question"] for q in kept if q["role"] == "primary"))
    missing = sorted(n for n in claim_nums if n not in _nums(pin) and not (n.isdigit() and len(n) == 4 and n in pin))
    if missing and not statement:
        issue("claim_figures_not_named_by_primary_questions", missing)

    # T0 judgment: only primary (and context-resolution) questions of T0; grounded; not resting on the input
    j = prim.get("judgment") or {}
    jtext = " ".join(str(j.get(f"{v}_if") or "") for v in ci.VERDICTS)
    prereq = {q["id"] for q in kept if q.get("purpose") == "context_resolution"}
    why = None
    if any(not str(j.get(f"{v}_if") or "").strip() for v in ci.VERDICTS):
        why = "missing_condition"
    elif [c for c in classify_numbers(jtext, grounded, claim_nums) if c["class"] == "invented"]:
        why = "ungrounded_number"
    elif set(_QID.findall(jtext)) - set(pids) - prereq:
        why = f"references_non_T0_or_missing:{sorted(set(_QID.findall(jtext)) - set(pids) - prereq)}"
    elif refers_to_input(jtext, ident):
        why = "verdict_rests_on_input_document"
    if statement and not why:   # heuristic only: kept, made visible
        named = [n for n in _NAME.findall(jtext) if n not in claim and not (speaker and set(ci.speaker_keys(n)) & set(ci.speaker_keys(speaker)))]
        if named:
            issue("judgment_names_person_not_in_target", named)
    extra = [k for k in j if k not in {f"{v}_if" for v in ci.VERDICTS}] + list(prim.get("_extra_judgment_keys") or [])
    if extra:
        g["notes"].append(f"non_formal_verdict_keys_ignored:{extra}")
    if why:
        g["repairs"].append(f"judgment_replaced_by_baseline({why})")
        j = ci.judgment_template(otype, pids, speaker)
    else:
        j = {f"{v}_if": j[f"{v}_if"] for v in ci.VERDICTS}
    mis = dict(raw.get("misleading") or {})
    if mis.get("risk") not in ("none", "low", "medium", "high"):
        mis = {"risk": "unknown", "conditions": mis.get("conditions") or ""}

    targets = [{"id": ci.PRIMARY_TARGET, "role": "primary", "object_type": otype, "proposition": prim.get("proposition") or claim,
                "speaker": speaker, "speaker_basis": speaker_basis, "question_ids": pids, "judgment": j, "affects_verdict": True,
                "relations": prim.get("relations") or s["relations"], "misleading": mis, "ambiguities": raw.get("ambiguities") or []}]
    for n, f in enumerate(further_raw, 1):
        targets.append({"id": f"T{n}", "role": "optional", "object_type": "further_investigation", "proposition": f.get("object"),
                        "question_ids": [q["id"] for q in kept if q["target_id"] == f"T{n}"], "judgment": f.get("judgment"),
                        "affects_verdict": False})
    loose = [q["id"] for q in kept if q["target_id"] == "T_opt"]
    if loose:
        targets.append({"id": "T_opt", "role": "optional", "object_type": "further_investigation", "proposition": None,
                        "question_ids": loose, "judgment": None, "affects_verdict": False})
    status = "llm" if not (g["repairs"] or g["dropped"]) else "llm_repaired"
    g["fallback"] = "field" if status == "llm_repaired" else "none"
    g["outcome"] = outcome(g)
    grounding = {"claim_facts": [x for x in (gr.get("claim_facts") or []) if anchor(x, claim)[0]] or
                 sorted({sp for q in kept for sp in q["serves"]}), "context_inferences": ctx, "assumptions": assumptions}
    return ci.finalize(item, s, targets, kept, grounding, status=status, guard=g, effort=effort,
                       input_source=ci.input_source_role(item, otype, speaker))


def _reaches(qs, start, target) -> bool:
    deps = {q["id"]: q["depends_on"] for q in qs}
    seen, stack = set(), [start]
    while stack:
        x = stack.pop()
        if x == target:
            return True
        if x in seen:
            continue
        seen.add(x)
        stack += deps.get(x, [])
    return False
