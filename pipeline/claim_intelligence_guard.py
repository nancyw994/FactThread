"""Deterministic guardrails for CIE model plans: parse, validate field by field, repair, fall back.

Field-level first: an invalid question, context item, evidence entry or judgment is dropped / repaired / replaced
and the valid rest of the plan is kept. Whole-plan fallback (rule plan) only when the core intent is wrong
(changed claim, wrong verification object that the questions also pursue, no primary object) or nothing usable is
left. Every action is recorded in plan["guard"]."""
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
_INPUT_REF = re.compile(r"\b(this|the|same) (?:[A-Z][\w./-]*\s+){0,3}(article|news release|press release|report under review|"
                        r"passage|document|story)\b|\bpassage\s+P\d+\b|\bP\d+\b|\bthe (cited|given|provided) (source|text)\b", re.I)
_CONTAINS_Q = re.compile(r"\b(contains?|includes?|appears?|states?|quotes?|indicates?|says?|mentions?|reports?)\b", re.I)
_INPUT_EVIDENCE = re.compile(r"\barticle\b|news release|press release|\bpassage\b|\bP\d+\b|this (?:report|document|story)", re.I)
_PRIMARY_WORDS = re.compile(r"\b(study|paper|journal|results?|data|table|methods|transcript|video|recording|audio|official|"
                            r"decision text|filing|record)\b", re.I)
_TRUTH_Q = re.compile(r"\b(independent\w*|indeed|in fact|actually|contradict\w*|confirm(?:s|ed)? that|"
                      r"support(?:ing)? (?:data|evidence)|evidence (?:that|of|for)|true|accurate(?:ly)? reflect|"
                      r"real cause|underlying caus)\b", re.I)
_SAID_Q = re.compile(r"\b(?:did|does|do|was|were|has|have)\b[^?]{0,90}?\b(?:say|said|state|stated|make|made|give|gave|"
                     r"quote|quoted|tell|told|write|wrote|announce|announced|claim|claimed|describe|attribute|express)\b|"
                     r"\bwhat\b[^?]{0,60}?\b(?:say|said|state|claim|explanation)\b|\bwho\b[^?]{0,40}\b(?:said|speaker|made)\b|"
                     r"verbatim|quoted (?:words|sentence|statement)|exact (?:words|wording|phrase|statement)", re.I)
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
            "questions": [{"id": q.get("id"), "role": "primary", "kind": q.get("kind"), "question": q.get("question"),
                           "serves": q.get("serves_spans") or [], "depends_on": q.get("depends_on") or [],
                           "evidence": {"primary": (q.get("evidence") or {}).get("primary_sources") or [],
                                        "corroborating": [], "counter": [x for x in [(q.get("evidence") or {}).get("refutes_if")] if x]}}
                          for q in p.get("questions") or [] if isinstance(q, dict)],
            "misleading": {"risk": mis.get("risk"), "conditions": mis.get("conditions")},
            "tier": {"lookup": "simple", "multi-part": "multi_part"}.get((p.get("complexity") or {}).get("tier"),
                                                                        (p.get("complexity") or {}).get("tier"))}


# ------------------------------------------------------------------------------------------------ validate
def validate(raw: Mapping[str, Any], item: Mapping[str, Any], s: Mapping[str, Any] | None = None,
             effort: str | None = None) -> dict[str, Any]:
    claim = item["claim"]
    s = s or ci.signals(claim)
    g = {"hard": [], "repairs": [], "dropped": [], "fallback": "none", "notes": []}
    passages = {p["id"]: norm(p["text"]) for p in item.get("passages") or []}
    doc = item.get("document") or {}
    meta = norm(" ".join(str(v) for v in doc.values() if v))
    sent = " ".join(passages.values()) + " " + meta

    def whole(reason):
        return ci.rule_plan(item, s, status="rules_fallback", reason=reason) | {
            "guard": {"hard": [reason], "repairs": [], "dropped": [], "fallback": "whole", "reason": reason}}

    if not isinstance(raw, Mapping):
        return whole("plan_not_object")
    if raw.get("claim_id") != item["claim_id"]:
        return whole("claim_id_mismatch")
    if norm(raw.get("original_claim")) != norm(claim):
        return whole("original_claim_changed")
    prim = dict(raw.get("primary") or {})
    otype = prim.get("object_type")
    if otype not in ci.OBJECT_TYPES:
        return whole("primary_object_missing")
    qs_raw = [dict(q) for q in raw.get("questions") or [] if isinstance(q, Mapping) and q.get("question")]
    if not qs_raw:
        return whole("no_questions")

    # 1 intent: object type vs deterministic expectation (the label AND what the questions pursue)
    exp = s["expected_object_types"]
    a = s["attribution"]
    if otype not in exp:
        key = [w.lower() for w in re.findall(r"[A-Za-z]{4,}", (a or {}).get("speaker") or "")] + (["stud"] if (a or {}).get("kind") == "research" else [])
        pursues_source = any(_SAID_Q.search(q["question"]) or any(k in q["question"].lower() for k in key) for q in qs_raw)
        if pursues_source:
            g["repairs"].append(f"object_type_relabelled:{otype}->{exp[0]}")
            otype = exp[0]
        else:
            plan = whole(f"core_intent_wrong:{otype} (expected {'/'.join(exp)})")
            cn = _nums(claim)
            plan["guard"]["also_found"] = [f"{q.get('id')}:invented_condition:{bad}" for q in qs_raw
                                           for bad in [[c["value"] for c in classify_numbers(q["question"], cn | _nums(sent), cn)
                                                        if c["class"] == "invented"]] if bad]
            return plan

    claim_nums = _nums(claim)
    grounded = claim_nums | _nums(sent)
    # 2 grounding: context inferences must quote the sent text; otherwise they become assumptions
    gr = raw.get("grounding") or {}
    ctx, assumptions = [], list(gr.get("assumptions") or [])
    for c in gr.get("context_inferences") or []:
        q = norm(c.get("quote"))
        if q and q.strip('"') and (q in sent or q.strip('"') in sent or q in norm(claim)):
            ctx.append({k: c.get(k) for k in ("ref", "resolved_to", "status", "passage_id", "quote")})
            if c.get("status") in ("inference",):
                grounded |= _nums(c.get("resolved_to") or "")
        elif c.get("status") in ("resolved", "inference") and c.get("resolved_to"):
            assumptions.append(f"unquoted context: {c.get('ref')} -> {c.get('resolved_to')}")
            g["repairs"].append(f"context_unquoted_to_assumption:{c.get('ref')}")
        elif c.get("status") == "unresolved":
            ctx.append({"ref": c.get("ref"), "status": "unresolved"})

    # 3 questions, one by one
    kept = []
    for q in qs_raw:
        qid = str(q.get("id"))
        text = norm(q["question"])
        role = q.get("role") if q.get("role") in ("primary", "further") else "primary"
        # circular: asking whether the input text itself contains the claim
        if _INPUT_REF.search(text) and _CONTAINS_Q.search(text):
            g["dropped"].append(f"{qid}:circular_question")
            continue
        # attributed claim: truth-of-content questions are further investigation, not the primary verdict
        if otype in ("source_statement", "quotation") and role == "primary" and q.get("kind") != "context" \
                and not _SAID_Q.search(text):
            role = "further"
            g["repairs"].append(f"{qid}:moved_to_further(truth_of_reported_content)")
        # numbers: grounded / derived / statistical requirement allowed; invented -> drop question
        cls = classify_numbers(text, grounded, claim_nums)
        bad = [c["value"] for c in cls if c["class"] == "invented"]
        if bad:
            g["dropped"].append(f"{qid}:invented_condition:{bad}")
            continue
        if cls:
            g["notes"].append(f"{qid}:numbers:{[(c['value'], c['class']) for c in cls]}")
        # spans
        serves = []
        for sp in q.get("serves") or []:
            got, how = anchor(sp, claim)
            if got:
                serves.append(got)
                if how != "verbatim":
                    g["repairs"].append(f"{qid}:span_{how}")
        if not serves:
            got, how = anchor(text, claim)
            if got and q.get("kind") == "literal":
                serves = [got]
                g["repairs"].append(f"{qid}:span_from_question_text")
            elif q.get("kind") == "literal":   # keep the question; it just cannot claim a literal span
                q = {**q, "kind": "implied"}
                g["repairs"].append(f"{qid}:literal_unanchored_as_implied")
            else:
                g["notes"].append(f"{qid}:implied_question_without_claim_span")
        # evidence roles; the input document is never primary evidence of its own claim
        ev = q.get("evidence") or {}
        prim_src, input_src = [], []
        for e in ev.get("primary") or []:
            el = norm(e)
            if re.search(r"\barticle\b|\bpassage\b|\bP\d+\b", el, re.I) or \
                    (_INPUT_EVIDENCE.search(el) and not _PRIMARY_WORDS.search(el)):
                input_src.append(e)
            else:
                prim_src.append(e)
        if input_src:
            g["repairs"].append(f"{qid}:input_source_demoted:{len(input_src)}")
        if not prim_src:
            prim_src = ci._primary_sources(otype, s)
            g["repairs"].append(f"{qid}:primary_evidence_filled")
        kept.append({"id": qid, "role": role, "kind": q.get("kind") if q.get("kind") in ("literal", "implied", "context") else "implied",
                     "question": q["question"], "serves": serves, "depends_on": [str(d) for d in q.get("depends_on") or []],
                     "origin": "llm",
                     "evidence": {"primary": prim_src, "corroborating": list(ev.get("corroborating") or []),
                                  "counter": list(ev.get("counter") or []), "input_source": input_src}})

    # 4 dependencies: drop unknown refs, break cycles, keep any legal order (ids need not be ascending)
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

    # 5 coverage of the claim: numbers, clauses, speaker; missing parts get a deterministic question
    primary_q = [q for q in kept if q["role"] == "primary"]
    if not primary_q:
        base = ci.rule_plan(item, s)["questions"][0]
        base["id"] = "R0"
        kept.insert(0, base)
        primary_q = [base]
        g["repairs"].append("primary_question_added(rule)")
    covered = norm(" ".join(sp for q in primary_q for sp in q["serves"]) + " " + " ".join(q["question"] for q in primary_q))
    missing_nums = sorted(n for n in claim_nums if n not in _nums(covered) and not (n.isdigit() and len(n) == 4 and n in covered))
    if a and a.get("speaker"):
        keys = [w.lower() for w in re.findall(r"[A-Za-z]{4,}", a["speaker"])]
        if keys and not any(k in covered.lower() for k in keys) and not any(k in norm(prim.get("speaker")).lower() for k in keys):
            g["repairs"].append("speaker_question_added")
            kept.insert(0, {**ci.rule_plan(item, s)["questions"][0], "id": "R0s"})
    if missing_nums:
        g["repairs"].append(f"number_question_added:{missing_nums}")
        kept.append({"id": "Rn", "role": "primary", "kind": "literal", "origin": "rule",
                     "question": f"What does the primary source report for the figure(s) {', '.join(missing_nums)} stated in the claim?",
                     "serves": [claim], "depends_on": [], "evidence": {"primary": ci._primary_sources(otype, s), "corroborating": [], "counter": []}})
    aug = ci.augment_questions(claim, s, " ".join(q["question"] for q in kept), 1)   # ambiguities alone do not count
    if aug:
        g["repairs"].append(f"implicit_checks_added:{[x['pattern'] for x in aug]}")
        kept += aug

    # 6 question budget by tier (primary first, rule additions kept)
    cap = ci.BUDGET[s["tier"]][2] + len([q for q in kept if q.get("origin") != "llm"])
    if len(kept) > cap:
        order = sorted(kept, key=lambda q: (q["role"] != "primary", q.get("origin") == "llm" and q["kind"] != "literal"))
        drop = {q["id"] for q in order[cap:]}
        g["dropped"] += [f"{i}:over_budget" for i in drop]
        kept = [q for q in kept if q["id"] not in drop]
        for q in kept:
            q["depends_on"] = [d for d in q["depends_on"] if d not in drop]

    # 7 primary judgment: 3 formal verdicts, primary questions only, no invented values; misleading separate
    j = prim.get("judgment") or {}
    further_ids = {q["id"] for q in kept if q["role"] == "further"}
    jtext = " ".join(str(j.get(f"{v}_if") or "") for v in ci.VERDICTS)
    j_invented = [c["value"] for c in classify_numbers(jtext, grounded, claim_nums) if c["class"] == "invented"]
    refs_further = sorted(set(_QID.findall(jtext)) & further_ids)
    extra = list(prim.get("_extra_judgment_keys") or []) + [k for k in j if k not in {f"{v}_if" for v in ci.VERDICTS}]
    if extra:
        g["repairs"].append(f"non_formal_verdict_keys_moved_to_misleading:{extra}")
    moved_now = [r for r in g["repairs"] if "moved_to_further" in r]
    if any(not str(j.get(f"{v}_if") or "").strip() for v in ci.VERDICTS) or j_invented or refs_further or moved_now:
        why = ("invented" if j_invented else f"uses_further:{refs_further}" if refs_further
               else "mixed_primary_and_further" if moved_now else "missing")
        g["repairs"].append(f"judgment_replaced({why})")
        pids = [q["id"] for q in kept if q["role"] == "primary"]
        j = {"supported_if": f"{', '.join(pids)} establish every element of the primary object as stated (qualifiers, scope, attribution kept).",
             "refuted_if": f"{', '.join(pids)} show an element contradicted for the same scope, period and source.",
             "insufficient_evidence_if": "A primary question cannot be answered from primary or corroborating evidence."}
    else:
        j = {f"{v}_if": j[f"{v}_if"] for v in ci.VERDICTS}
    further = [{"object": f.get("object"), "question_ids": [i for i in f.get("question_ids") or [] if i in further_ids],
                "judgment": f.get("judgment"), "affects_verdict": False} for f in raw.get("further") or [] if isinstance(f, Mapping)]
    moved = sorted(further_ids - {i for f in further for i in f["question_ids"]})
    if moved:
        further.append({"object": "truth of the reported content" if otype in ("source_statement", "quotation") else "further investigation",
                        "question_ids": moved, "judgment": None, "affects_verdict": False})
    mis = dict(raw.get("misleading") or {})
    if mis.get("risk") not in ("none", "low", "medium", "high"):
        mis = {"risk": "unknown", "conditions": mis.get("conditions") or ""}

    if not [q for q in kept if q.get("origin") == "llm"]:
        plan = whole("no_valid_model_question")
        plan["guard"]["dropped"] = list(g["dropped"])
        return plan
    status = "llm" if not (g["repairs"] or g["dropped"]) else "llm_repaired"
    g["fallback"] = "field" if status == "llm_repaired" else "none"
    grounding = {"claim_facts": [x for x in (gr.get("claim_facts") or []) if anchor(x, claim)[0]] or
                 sorted({sp for q in kept for sp in q["serves"]}), "context_inferences": ctx, "assumptions": assumptions}
    return ci.finalize(item, s, {"object_type": otype, "speaker": prim.get("speaker") or (a or {}).get("speaker"),
                                 "proposition": prim.get("proposition") or claim, "relations": prim.get("relations") or s["relations"],
                                 "judgment": j, "misleading": mis, "ambiguities": raw.get("ambiguities") or []},
                       kept, further, grounding, status=status, guard=g, effort=effort)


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
