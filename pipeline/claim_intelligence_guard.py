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


# ------------------------------------------------------------------------------------------------ target / roles
_INPUT_EXPLICIT = re.compile(r"\b(article|passage|news release|press release|excerpt|snippet|input|story|news report)\b|\bP\d+\b|"
                             r"\b(?:the|this|that|same|above|given|provided|cited) (?:source|text|document|report|piece|item|release)\b|"
                             r"^(?:the |this |that )?same\b", re.I)
_TEXT_VERB = r"(?:contain|contains|include|includes|report|reports|state|states|say|says|quote|quotes|mention|mentions|" \
             r"show|shows|feature|features|carry|carries|print|prints|present|presents|use|uses|indicate|indicates|appear|" \
             r"provide|provides|give|gives|offer|offers|cite|cites|confirm|confirms|support|supports)"
_SUBJECT = re.compile(r"^\s*(?:does|did|do|is|was|has|have)\s+(?P<subj>.{1,90}?)\s+" + _TEXT_VERB + r"\b", re.I)
_WORDING = re.compile(r"\b(sentence|statement|wording|words|phrase|verbatim|exact|quotation|quoted|line)\b", re.I)
_SAID_SUBJ = re.compile(r"\b(?:did|does|has|was|were)\s+(?P<subj>[^?]{1,70}?)\s+(?:say|said|state|stated|make|made|give|gave|"
                        r"tell|told|write|wrote|announce|announced|claim|claimed|issue|issued)\b", re.I)
_GENERIC_SUBJ = re.compile(r"^(?:the\s+)?(?:quoted speaker|unnamed speaker|speaker|source|person|official|he|she|they|it|someone|anyone|this person|"
                           r"the quoted (?:person|speaker)|the named (?:person|speaker|source))$", re.I)


def resolve_speaker(s: Mapping[str, Any], model_speaker: Any, claim: str, sent: str) -> tuple[str | None, str, list[str]]:
    """Target speaker: the claim's own attribution wins; otherwise the model's speaker if the sent context names it;
    otherwise the model's speaker marked unverified, or unresolved. Conflicts are recorded, never silently mixed."""
    notes = []
    det = (s.get("attribution") or {}).get("speaker")
    ms = re.sub(r"\s*\([^)]*\)", "", norm(model_speaker)).strip(" ,;") or None
    if ms and (re.search(r"\b(unspecified|unknown|author of the claim|not stated|n/?a|unnamed)\b", ms, re.I)
               or _GENERIC_SUBJ.match(ms)):
        ms = None
    if det:
        if ms and ci.speaker_keys(ms) and not set(ci.speaker_keys(ms)) & set(ci.speaker_keys(det)):
            notes.append(f"speaker_conflict(model={ms!r}, claim={det!r}) -> claim text kept")
        return det, "claim_text", notes
    if ms:
        keys = ci.speaker_keys(ms)
        found = [k for k in keys if k in (sent + " " + claim).lower()]
        if keys and len(found) * 2 >= len(keys):
            return ms, "context", notes
        return ms, "model_unverified", notes
    return None, "unresolved", notes


def _is_input_subject(subj: str, doc: Mapping[str, Any]) -> bool:
    """Is this text (a question's subject or an evidence entry) the checked document itself? Explicit references to
    the article/passage/release/'the source' are; a named original record (study, paper, data, transcript) is not,
    even when it shares the publisher's name; otherwise a publisher/title match is."""
    if _INPUT_EXPLICIT.search(subj):
        return True
    if _PRIMARY_WORDS.search(subj):
        return False
    keys = set(ci.speaker_keys(" ".join(str(doc.get(k) or "") for k in ("title", "publisher"))))
    return bool(keys & set(ci.speaker_keys(subj)))


def question_target(text: str, claim: str, otype: str, doc: Mapping[str, Any], input_role: str) -> str | None:
    """None when the question pursues the verification target. Otherwise what it really checks:
    input_fidelity  - asks what the checked document itself says (it cannot prove its own described facts);
    wording_check   - asks whether some text carries the claim's own words although the target is not a quotation.
    Decided from the question's subject (which text is asked about) and the target, not from fixed sentences."""
    m = _SUBJECT.search(text)
    subj = m.group("subj") if m else ""
    if m and _is_input_subject(subj, doc):
        if otype in ci._STATEMENT_TYPES and input_role.startswith("direct"):
            return None            # the publisher's own document is direct proof of its own statement
        return "input_fidelity"
    if m and otype not in ("quotation",) and _WORDING.search(text):
        quoted = re.findall(r'"([^"]{12,})"', text)
        if otype not in ci._STATEMENT_TYPES or any(anchor(x, claim)[1] in ("verbatim", "ellipsis") and
                                                   len(_words(x)) >= 0.5 * len(_words(claim)) for x in quoted):
            return "wording_check"
    return None


def speaker_mismatch(text: str, speaker: str | None) -> str | None:
    """A 'did X say' question naming someone other than the target speaker."""
    m = _SAID_SUBJ.search(text)
    if not m or not speaker:
        return None
    subj = m.group("subj").strip()
    if _GENERIC_SUBJ.match(subj) or not ci.speaker_keys(subj) or _INPUT_EXPLICIT.search(subj) or _PRIMARY_WORDS.search(subj):
        return None
    return None if set(ci.speaker_keys(subj)) & set(ci.speaker_keys(speaker)) else subj


def outcome(g: Mapping[str, Any]) -> str:
    """raw_accepted | repaired (model content kept, form fixed) | partial_fallback (some fields replaced by rules or
    removed) | whole_fallback."""
    if g.get("fallback") == "whole":
        return "whole_fallback"
    partial = ("dropped", "added", "judgment_replaced", "primary_evidence_filled", "moved_to_", "converted_to_context",
               "relabelled", "speaker_mismatch")
    if g.get("dropped") or any(any(k in r for k in partial) for r in g.get("repairs") or []):
        return "partial_fallback"
    return "repaired" if g.get("repairs") else "raw_accepted"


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
    prim = dict((raw.get("primary") if isinstance(raw, Mapping) else None) or {})
    speaker, speaker_basis, sp_notes = resolve_speaker(s, prim.get("speaker"), claim, sent)

    def whole(reason, **extra):
        plan = ci.rule_plan(item, s, status="rules_fallback", reason=reason, speaker=speaker, speaker_basis=speaker_basis)
        plan["guard"] = {"hard": [reason], "repairs": [], "dropped": [], "fallback": "whole", "reason": reason,
                         "outcome": "whole_fallback", "notes": sp_notes, **extra}
        return plan

    if not isinstance(raw, Mapping):
        return whole("plan_not_object")
    if raw.get("claim_id") != item["claim_id"]:
        return whole("claim_id_mismatch")
    if norm(raw.get("original_claim")) != norm(claim):
        return whole("original_claim_changed")
    otype = prim.get("object_type")
    if otype not in ci.OBJECT_TYPES:
        return whole("primary_object_missing")
    qs_raw = [dict(q) for q in raw.get("questions") or [] if isinstance(q, Mapping) and q.get("question")]
    if not qs_raw:
        return whole("no_questions")
    claim_nums = _nums(claim)
    grounded = claim_nums | _nums(sent)

    # 1 intent: object type vs deterministic expectation (the label AND what the questions pursue)
    exp = s["expected_object_types"]
    a = s["attribution"]
    if otype not in exp:
        key = ci.speaker_keys((a or {}).get("speaker") or speaker) + (["stud"] if (a or {}).get("kind") == "research" else [])
        pursues_source = any(_SAID_Q.search(q["question"]) or any(k in q["question"].lower() for k in key) for q in qs_raw)
        if pursues_source:
            g["repairs"].append(f"object_type_relabelled:{otype}->{exp[0]}")
            otype = exp[0]
        else:
            return whole(f"core_intent_wrong:{otype} (expected {'/'.join(exp)})",
                         also_found=[f"{q.get('id')}:invented_condition:{bad}" for q in qs_raw
                                     for bad in [[c["value"] for c in classify_numbers(q["question"], grounded, claim_nums)
                                                  if c["class"] == "invented"]] if bad])
    statement = otype in ci._STATEMENT_TYPES
    if not statement:
        speaker, speaker_basis = None, "not_applicable"
    g["notes"] += sp_notes if statement else []
    src = ci.input_source_role(item, otype, speaker)

    # 2 grounding: context inferences must quote the sent text; otherwise they become assumptions
    gr = raw.get("grounding") or {}
    ctx, assumptions = [], list(gr.get("assumptions") or [])
    for c in gr.get("context_inferences") or []:
        qt = norm(c.get("quote"))
        if qt and qt.strip('"') and (qt in sent or qt.strip('"') in sent or qt in norm(claim)):
            ctx.append({k: c.get(k) for k in ("ref", "resolved_to", "status", "passage_id", "quote")})
            if c.get("status") in ("inference",):
                grounded |= _nums(c.get("resolved_to") or "")
        elif c.get("status") in ("resolved", "inference") and c.get("resolved_to"):
            assumptions.append(f"unquoted context: {c.get('ref')} -> {c.get('resolved_to')}")
            g["repairs"].append(f"context_unquoted_to_assumption:{c.get('ref')}")
        elif c.get("status") == "unresolved":
            ctx.append({"ref": c.get("ref"), "status": "unresolved"})

    # 3 questions, one by one: target role first, then numbers, spans, evidence roles
    kept, converted_primary = [], []
    for q in qs_raw:
        qid = str(q.get("id"))
        text = norm(q["question"])
        role = q.get("role") if q.get("role") in ("primary", "further") else "primary"
        purpose = None
        tgt = question_target(text, claim, otype, doc, src["role"])
        if tgt and q.get("kind") != "context":
            g["repairs"].append(f"{qid}:converted_to_context({tgt})")
            if role == "primary":
                converted_primary.append(qid)
            role, purpose = "context", tgt
        elif q.get("kind") == "context":
            role, purpose = "context", "context_resolution"
        if statement and role == "primary":
            other = speaker_mismatch(text, speaker)
            if other:
                role = "further"
                g["repairs"].append(f"{qid}:speaker_mismatch({other!r} vs target {speaker!r})_moved_to_further")
            elif not _SAID_Q.search(text):
                role = "further"
                g["repairs"].append(f"{qid}:moved_to_further(truth_of_reported_content)")
        cls = classify_numbers(text, grounded, claim_nums)
        bad = [c["value"] for c in cls if c["class"] == "invented"]
        if bad:
            g["dropped"].append(f"{qid}:invented_condition:{bad}")
            continue
        if cls:
            g["notes"].append(f"{qid}:numbers:{[(c['value'], c['class']) for c in cls]}")
        serves = []
        for sp in q.get("serves") or []:
            got, how = anchor(sp, claim)
            if got:
                serves.append(got)
                if how != "verbatim":
                    g["repairs"].append(f"{qid}:span_{how}")
        kind = q.get("kind") if q.get("kind") in ("literal", "implied", "context") else "implied"
        if not serves and role != "context":
            got, how = anchor(text, claim)
            if got and kind == "literal":
                serves = [got]
                g["repairs"].append(f"{qid}:span_from_question_text")
            elif kind == "literal":
                kind = "implied"
                g["repairs"].append(f"{qid}:literal_unanchored_as_implied")
            else:
                g["notes"].append(f"{qid}:implied_question_without_claim_span")
        # evidence roles: the checked document is the INPUT SOURCE; it is primary evidence only for a context /
        # input-fidelity step, or for a statement whose speaker is the document's own publisher
        ev = q.get("evidence") or {}
        prim_src, input_src = [], []
        for e in ev.get("primary") or []:
            el = norm(e)
            is_input = bool(re.search(r"\barticle\b|\bpassage\b|\bP\d+\b", el, re.I) or
                            (_INPUT_EVIDENCE.search(el) and not _PRIMARY_WORDS.search(el)) or
                            (_is_input_subject(el, doc) and not _PRIMARY_WORDS.search(el)))
            (input_src if is_input else prim_src).append(e)
        if input_src and role != "context":
            g["repairs"].append(f"{qid}:input_source_demoted:{len(input_src)}")
        if role == "context":
            prim_src, input_src = [], input_src + prim_src
        elif not prim_src:
            prim_src = ci._primary_sources(otype if role == "primary" else ci._content_type(s), s)
            g["repairs"].append(f"{qid}:primary_evidence_filled")
        kept.append({"id": qid, "role": role, "kind": "context" if role == "context" else kind,
                     **({"purpose": purpose} if purpose else {}),
                     "question": q["question"], "serves": serves, "depends_on": [str(d) for d in q.get("depends_on") or []],
                     "origin": "llm",
                     "evidence": {"primary": prim_src, "corroborating": [] if role == "context" else list(ev.get("corroborating") or []),
                                  "counter": [] if role == "context" else list(ev.get("counter") or []), "input_source": input_src}})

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

    if not [q for q in kept if q["role"] in ("primary", "further")]:
        return whole("no_target_question_from_model", dropped=list(g["dropped"]),
                     converted=[r for r in g["repairs"] if "converted_to_context" in r])

    # 5 target coverage: a primary question for the target (same object, same speaker), claim numbers
    base = ci.rule_plan(item, s, speaker=speaker, speaker_basis=speaker_basis)["questions"][0]
    primary_q = [q for q in kept if q["role"] == "primary"]
    cw = set(_words(claim))

    def pursues_target(q):
        if statement:
            return bool(_SAID_Q.search(q["question"]))
        return len(cw & set(_words(q["question"] + " " + " ".join(q["serves"])))) >= 0.5 * len(cw)
    need_base = not any(pursues_target(q) for q in primary_q) and (not primary_q or bool(converted_primary) or statement)
    if need_base and not (base["question"] in {q["question"] for q in kept}):
        q0 = {**base, "id": "R0", "question": ci.statement_question(speaker) if statement else base["question"]}
        kept.insert(0, q0)
        g["repairs"].append("target_question_added(rule)" + (f":replaces_context:{converted_primary}" if converted_primary else ""))
        primary_q = [q for q in kept if q["role"] == "primary"]
    covered = norm(" ".join(sp for q in primary_q for sp in q["serves"]) + " " + " ".join(q["question"] for q in primary_q))
    missing_nums = sorted(n for n in claim_nums if n not in _nums(covered) and not (n.isdigit() and len(n) == 4 and n in covered))
    if missing_nums and not statement:   # in a statement the figures are words of the statement, covered by its question
        g["repairs"].append(f"number_question_added:{missing_nums}")
        kept.append({"id": "Rn", "role": "primary", "kind": "literal", "origin": "rule",
                     "question": f"What does the primary source report for the figure(s) {', '.join(missing_nums)} stated in the claim?",
                     "serves": [claim], "depends_on": [], "evidence": {"primary": ci._primary_sources(otype, s), "corroborating": [], "counter": []}})
    aug, cov = ci.coverage(claim, s, kept, otype, speaker, 1)
    if aug:
        g["repairs"].append(f"implicit_checks_added:{[(x['pattern'], x['role']) for x in aug]}")
        kept += aug

    # 6 question budget by tier (primary first, rule additions kept, context steps are cheap and kept)
    cap = ci.BUDGET[s["tier"]][2] + len([q for q in kept if q.get("origin") != "llm" or q["role"] == "context"])
    if len(kept) > cap:
        order = sorted(kept, key=lambda q: (q["role"] != "primary", q.get("origin") == "llm" and q["kind"] != "literal"))
        drop = {q["id"] for q in order[cap:]}
        g["dropped"] += [f"{i}:over_budget" for i in drop]
        kept = [q for q in kept if q["id"] not in drop]
        for q in kept:
            q["depends_on"] = [d for d in q["depends_on"] if d not in drop]

    # 7 primary judgment: 3 formal verdicts over PRIMARY questions only; misleading separate
    j = prim.get("judgment") or {}
    pids = [q["id"] for q in kept if q["role"] == "primary"]
    jtext = " ".join(str(j.get(f"{v}_if") or "") for v in ci.VERDICTS)
    j_invented = [c["value"] for c in classify_numbers(jtext, grounded, claim_nums) if c["class"] == "invented"]
    # judgment may name primary questions and context-resolution prerequisites, never further / input checks
    prereq = {q["id"] for q in kept if q.get("purpose") == "context_resolution"}
    refs_other = sorted(set(_QID.findall(jtext)) - set(pids) - prereq)
    extra = list(prim.get("_extra_judgment_keys") or []) + [k for k in j if k not in {f"{v}_if" for v in ci.VERDICTS}]
    if extra:
        g["repairs"].append(f"non_formal_verdict_keys_moved_to_misleading:{extra}")
    target_changed = [r for r in g["repairs"] if "moved_to_further" in r or "converted_to_context" in r
                      or "relabelled" in r or r.startswith("target_question_added")]
    if any(not str(j.get(f"{v}_if") or "").strip() for v in ci.VERDICTS) or j_invented or refs_other or target_changed:
        why = ("invented" if j_invented else f"uses_non_primary:{refs_other}" if refs_other
               else "target_changed" if target_changed else "missing")
        g["repairs"].append(f"judgment_replaced({why})")
        j = ci.judgment_template(otype, pids, speaker)
    else:
        j = {f"{v}_if": j[f"{v}_if"] for v in ci.VERDICTS}
        added = [q["id"] for q in kept if q["role"] == "primary" and q.get("origin") != "llm"]
        if added:   # model conditions kept; the rule checks it did not foresee are required too
            g["repairs"].append(f"judgment_extended_with_rule_checks:{added}")
            j = {k: (v + f" (Also required: {', '.join(added)}.)" if k != "insufficient_evidence_if" else v) for k, v in j.items()}
    further_ids = {q["id"] for q in kept if q["role"] == "further"}
    further = [{"object": f.get("object"), "question_ids": [i for i in f.get("question_ids") or [] if i in further_ids],
                "judgment": f.get("judgment"), "affects_verdict": False} for f in raw.get("further") or [] if isinstance(f, Mapping)]
    moved = sorted(further_ids - {i for f in further for i in f["question_ids"]})
    if moved:
        further.append({"object": "truth of the reported content" if statement else "further investigation",
                        "question_ids": moved, "judgment": None, "affects_verdict": False})
    mis = dict(raw.get("misleading") or {})
    if mis.get("risk") not in ("none", "low", "medium", "high"):
        mis = {"risk": "unknown", "conditions": mis.get("conditions") or ""}

    status = "llm" if not (g["repairs"] or g["dropped"]) else "llm_repaired"
    g["fallback"] = "field" if status == "llm_repaired" else "none"
    g["outcome"] = outcome(g)
    grounding = {"claim_facts": [x for x in (gr.get("claim_facts") or []) if anchor(x, claim)[0]] or
                 sorted({sp for q in kept for sp in q["serves"]}), "context_inferences": ctx, "assumptions": assumptions}
    target = {"object_type": otype, "speaker": speaker, "speaker_basis": speaker_basis}
    return ci.finalize(item, s, {"object_type": otype, "speaker": speaker, "target": target,
                                 "proposition": prim.get("proposition") or claim, "relations": prim.get("relations") or s["relations"],
                                 "judgment": j, "misleading": mis, "ambiguities": raw.get("ambiguities") or []},
                       kept, further, grounding, status=status, guard=g, effort=effort, coverage=cov, input_source=src)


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
