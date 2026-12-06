"""Structured Claim Understanding on the two product paths, offline (SCU V1 Experimental Integration).

* Article/PDF extraction: ArticleBook -> provider_extract (fake llm_client, scripted replies) -> extract_claims ->
  intake -> validation -> stored structured claims.
* Typed claim: App.start -> understand_user_claim (deterministic, no model call) -> run meta -> snapshot.

Every reply here is synthetic; no model, network or ledger is used. Passing says the wiring and the deterministic
checks behave as designed; it says nothing about how well a model would write semantic blocks."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
import tempfile
import time
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "web", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import articles  # noqa: E402
import check_server  # noqa: E402
import claim_understanding as cu  # noqa: E402
import extract_claims  # noqa: E402
import injection  # noqa: E402
from network_guard import no_network  # noqa: E402

DEFAULT_PROMPT_SHA = "220814bc559bcf768ef04d964b081f17f9adad162bb9e2b6ba06c80430df6965"
S = cu.SEMANTIC_SCHEMA


@contextmanager
def flags(**values):
    """cu=on/off, semantic=on/off; anything not given is removed from the environment."""
    env = {}
    if values.get("cu"):
        env[cu.ENV] = values["cu"]
    if values.get("semantic"):
        env[cu.SEMANTIC_ENV] = values["semantic"]
    with mock.patch.dict(os.environ, env, clear=False):
        for name in (cu.ENV, cu.SEMANTIC_ENV):
            if name not in env:
                os.environ.pop(name, None)
        yield


class FakeLLM(types.ModuleType):
    """Stands in for scripts/llm_client: records every request, returns scripted replies, never sends anything."""

    def __init__(self, *contents):
        super().__init__("llm_client")
        self.replies = list(contents)
        self.requests = []

    def configure_providers(self, **kwargs):
        pass

    def ask_llm_usage(self, system, user, **kwargs):
        self.requests.append({"instructions": system["instructions"], "user": user, **kwargs})
        reply = self.replies.pop(0)
        content, finish = (reply if isinstance(reply, tuple) else (reply, "stop"))
        return {"content": content, "finish_reason": finish, "content_source": "content", "usage": {},
                "max_completion_tokens": kwargs.get("max_completion_tokens"), "attempts": []}


def claims_json(*quotes, normalized=None, block=None, raw_block=None):
    normalized = normalized or {}
    body = {"claims": [{"id": f"x{i + 1}", "source_quote": q, "normalized_claim": normalized.get(q, q),
                        "category": "checkable_fact", "missing_context": [], "verification_scope": "external_fact"}
                       for i, q in enumerate(quotes)]}
    if block is not None:
        body["claim_understanding"] = block
    text = json.dumps(body, ensure_ascii=False)
    if raw_block is not None:    # a hand-made tail, e.g. a cut-off block
        text = text[:-1] + ', "claim_understanding": ' + raw_block
    return text


def entry(quote, operator, *subs, **extra):
    return {"source_quote": quote, "logical_operator": operator, "subclaims": list(subs), **extra}


def sub(text, quotes, role="conjunct", **kw):
    return {"text": text, "source_quotes": quotes, "role": role, **kw}


def run_article(text, fake, *, document=None, folder=None):
    own = folder is None
    tmp = tempfile.TemporaryDirectory() if own else None
    folder = Path(tmp.name) if own else folder
    try:
        with mock.patch.dict(sys.modules, {"llm_client": fake}), no_network() as guard:
            book = articles.ArticleBook(view=lambda *a, **k: {}, extract=articles.provider_extract, articles_dir=folder,
                                        documents=(lambda uid: document) if document else None)
            snap = book.start_extract(text, upload_id="doc-1" if document else None)
            for _ in range(800):
                snap = book.snapshot(snap["id"])
                if snap["status"] != "running":
                    break
                time.sleep(0.01)
            path = folder / f"{snap['id']}.json"
            for _ in range(800):
                if path.exists() and json.loads(path.read_text(encoding="utf-8")).get("status") == snap["status"]:
                    break
                time.sleep(0.01)
            saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            assert guard.attempts == [], guard.attempts
        return snap, saved
    finally:
        if own:
            tmp.cleanup()


def by_candidate(snap):
    return {c["source"]["candidate_id"]: c for c in snap["claim_understanding"]["claims"]}


def codes(record):
    return {w["code"] for w in record["fidelity_warnings"]}


# --------------------------------------------------------------------------- prompt versioning
class PromptVersioningTests(unittest.TestCase):
    def test_default_prompt_is_unchanged_with_and_without_deterministic_understanding(self) -> None:
        self.assertEqual(hashlib.sha256(articles.PROMPT.read_bytes()).hexdigest(), DEFAULT_PROMPT_SHA)
        self.assertEqual(articles.PROMPT_VERSION, "article-claims-v3")
        base = articles.PROMPT.read_text(encoding="utf-8")
        for setting in ({}, {"cu": "on"}, {"semantic": "on"}):          # semantic alone does nothing
            with flags(**setting):
                self.assertEqual(articles.extraction_prompt(), base)

    def test_experimental_prompt_is_the_default_plus_a_versioned_addendum(self) -> None:
        base = articles.PROMPT.read_text(encoding="utf-8")
        with flags(cu="on", semantic="on"):
            prompt = articles.extraction_prompt()
        self.assertTrue(prompt.startswith(base.rstrip("\n")))
        self.assertIn(S, prompt)
        self.assertIn("claim-understanding-semantic-exp1", prompt)
        self.assertNotEqual(prompt, base)
        self.assertEqual(hashlib.sha256(articles.PROMPT.read_bytes()).hexdigest(), DEFAULT_PROMPT_SHA)

    def test_fingerprint_changes_only_for_the_experimental_prompt(self) -> None:
        with flags():
            off = articles._extraction_fingerprint()
        with flags(cu="on"):
            deterministic = articles._extraction_fingerprint()
        with flags(cu="on", semantic="on"):
            experimental = articles._extraction_fingerprint()
        self.assertEqual(off, deterministic)          # a deterministic-only run reuses default extractions
        self.assertNotEqual(off, experimental)        # an experimental extraction is never mixed with default ones


# --------------------------------------------------------------------------- article path
TRUST = "The Fjord Trust was founded in 2004. It manages 30 reserves, and it employs 12 rangers."
T1, T2 = "The Fjord Trust was founded in 2004.", "It manages 30 reserves, and it employs 12 rangers."
T2N = {T2: "The Fjord Trust manages 30 reserves and employs 12 rangers."}
TRUST_BLOCK = {"schema": S, "claims": [entry(T2, "and",
    sub("The Fjord Trust manages 30 reserves.", ["It manages 30 reserves"],
        context=[{"quote": T1, "resolves": "It", "resolved_to": "Fjord Trust"}]),
    sub("The Fjord Trust employs 12 rangers.", ["it employs 12 rangers"],
        context=[{"quote": T1, "resolves": "it", "resolved_to": "Fjord Trust"}]), candidate_id="x9")]}


class ArticlePathTests(unittest.TestCase):
    def test_flag_off_on_parity_and_one_request_each(self) -> None:
        # the default prompt never asks for a block, so off / deterministic-only get the default reply; the
        # experimental prompt gets the same reply plus a block, and must publish exactly the same candidates
        replies = {"off": claims_json(T1, T2, normalized=T2N), "cu": claims_json(T1, T2, normalized=T2N),
                   "semantic": claims_json(T1, T2, normalized=T2N, block=TRUST_BLOCK)}
        results = {}
        for name, setting in (("off", {}), ("cu", {"cu": "on"}), ("semantic", {"cu": "on", "semantic": "on"})):
            fake = FakeLLM(replies[name])
            with flags(**setting):
                results[name] = run_article(TRUST, fake) + (fake,)
        base = articles.PROMPT.read_text(encoding="utf-8")
        for name, (snap, saved, fake) in results.items():
            self.assertEqual(len(fake.requests), 1, name)                  # no extra request in any setting
            self.assertEqual(snap["candidates"], results["off"][0]["candidates"], name)
            self.assertEqual(saved["candidates"], results["off"][1]["candidates"], name)
            self.assertEqual(snap["extraction_status"], results["off"][0]["extraction_status"], name)
        off_snap, off_saved, off_fake = results["off"]
        self.assertNotIn("claim_understanding", off_snap)
        self.assertNotIn("claim_understanding", off_saved)
        self.assertEqual(off_fake.requests[0]["instructions"], base)
        self.assertEqual(results["cu"][2].requests[0]["instructions"], base)
        self.assertNotEqual(results["semantic"][2].requests[0]["instructions"], base)
        for key in ("max_completion_tokens", "response_format", "reasoning_effort", "model"):
            self.assertEqual(results["semantic"][2].requests[0].get(key), off_fake.requests[0].get(key), key)
        self.assertEqual(results["cu"][0]["claim_understanding"]["semantic_response"]["status"], "not_requested")
        sem = results["semantic"][0]["claim_understanding"]
        self.assertEqual(sem["semantic_response"]["status"], "validated")
        self.assertEqual(sem["semantic_response"]["model_calls_added"], 0)
        self.assertEqual(sem["prompt_version"], articles.SEMANTIC_PROMPT_VERSION)
        compound = by_candidate(results["semantic"][0])["c2"]          # model id x9 ignored, linked by quote
        self.assertEqual(compound["logical_structure"]["operator"], "and")
        self.assertEqual([s["grounding_status"] for s in compound["atomic_subclaims"]], ["context_resolved"] * 2)
        self.assertEqual(compound["decomposition_status"], "decomposed_complete")
        self.assertTrue(any("ignored; linked by source_quote" in n for n in compound["semantic"]["notes"]))

    def test_semantic_block_is_linked_by_quote_when_extraction_renumbers(self) -> None:
        bad = "This sentence is not in the article."
        reply = claims_json(bad, T2, normalized=T2N, block={"schema": S, "claims": [dict(TRUST_BLOCK["claims"][0], candidate_id="x2")]})
        fake = FakeLLM(reply, claims_json(T1, T2, normalized=T2N))      # repair returns the claims again
        with flags(cu="on", semantic="on"):
            snap, _ = run_article(TRUST, fake)
        records = by_candidate(snap)
        linked = [cid for cid, r in records.items() if r["semantic"]["status"] == "validated"]
        self.assertEqual(len(linked), 1)
        self.assertEqual(records[linked[0]]["source_text"], T2)
        self.assertEqual([r["attempt"] for r in snap["claim_understanding"]["semantic_response"]["intake"]],
                         ["initial", "repair"][:len(fake.requests)])

    def test_failure_states_are_explicit_and_never_touch_candidates(self) -> None:
        many = {"schema": S, "claims": [dict(TRUST_BLOCK["claims"][0]) for _ in range(13)]}
        huge = {"schema": S, "claims": [entry(T2, "and", sub("x" * 200, [T2]))] * 1, "padding": "y" * 20_000}
        incomplete = {"schema": S, "claims": [TRUST_BLOCK["claims"][0], {"source_quote": T1, "logical_operator": "atomic"}]}
        ungrounded = {"schema": S, "claims": [entry(T2, "and", sub("The Fjord Trust manages 30 reserves.", ["It manages 31 reserves"]))]}
        too_many_subs = {"schema": S, "claims": [entry(T2, "and", *[sub("The Fjord Trust manages 30 reserves.", ["It manages 30 reserves"])] * 5)]}
        cases = {
            "absent": (None, "absent"),
            "malformed_type": ("not an object", "malformed"),
            "malformed_schema": ({"schema": "other", "claims": []}, "malformed"),
            "oversized_count": (many, "oversized"),
            "oversized_chars": (huge, "oversized"),
            "incomplete": (incomplete, "partial"),
            "ungrounded": (ungrounded, "rejected"),
            "over_entry_limit": (too_many_subs, "rejected"),
        }
        with flags():
            baseline, baseline_saved = run_article(TRUST, FakeLLM(claims_json(T1, T2, normalized=T2N)))
        for name, (block, expected) in cases.items():
            with self.subTest(name), flags(cu="on", semantic="on"):
                fake = FakeLLM(claims_json(T1, T2, normalized=T2N, block=block))
                snap, saved = run_article(TRUST, fake)
                self.assertEqual(len(fake.requests), 1)
                self.assertEqual(snap["candidates"], baseline["candidates"])
                self.assertEqual(saved["candidates"], baseline_saved["candidates"])
                result = snap["claim_understanding"]
                self.assertEqual(result["semantic_response"]["status"], expected)
                self.assertEqual(result["status"], "ok")
                self.assertEqual(len(result["claims"]), 2)          # deterministic understanding always present
                if expected != "partial":
                    self.assertEqual(result["semantic_response"]["claims_with_validated_semantics"], 0)
                self.assertEqual(saved["claim_understanding"], result)
        # an ungrounded block keeps the claim's deterministic status and says why the block was rejected
        with flags(cu="on", semantic="on"):
            snap, _ = run_article(TRUST, FakeLLM(claims_json(T1, T2, normalized=T2N, block=ungrounded)))
        rec = by_candidate(snap)["c2"]
        self.assertEqual(rec["semantic"]["status"], "rejected")
        self.assertTrue(any("not in the article" in e for e in rec["semantic"]["errors"]))
        self.assertEqual(rec["atomic_subclaims"], [])

    def test_truncated_reply_is_refused_as_before_and_adds_no_request(self) -> None:
        cut = claims_json(T1, T2, normalized=T2N, raw_block='{"schema": "%s", "claims": [{"source_quote": "It man' % S)
        outcomes = {}
        for name, setting in (("off", {}), ("semantic", {"cu": "on", "semantic": "on"})):
            fake = FakeLLM((cut, "length"), (cut, "length"))
            with flags(**setting):
                snap, _ = run_article(TRUST, fake)
            outcomes[name] = (snap, len(fake.requests))
        self.assertEqual(outcomes["off"][1], outcomes["semantic"][1])
        for key in ("status", "extraction_status", "candidates", "error"):
            self.assertEqual(outcomes["off"][0][key], outcomes["semantic"][0][key], key)
        self.assertEqual(outcomes["semantic"][0]["extraction_status"], "output_truncated")
        self.assertNotIn("claim_understanding", outcomes["semantic"][0])     # nothing from a cut reply is used
        row = cu.intake_semantic({"schema": S, "claims": []}, outcome_status="output_truncated", finish_reason="length")
        self.assertEqual(row["status"], "truncated")

    def test_parse_guard_never_takes_the_semantic_block_for_the_extraction(self) -> None:
        good = claims_json(T1, T2, block=TRUST_BLOCK)
        self.assertEqual(len(articles._parse_extract(good, skip_semantic=True)["claims"]), 2)
        broken = good[:-1]       # outer object never closed; the inner semantic block is complete
        with self.assertRaises(extract_claims.ExtractionParseError):
            articles._parse_extract(broken, skip_semantic=True)
        other = claims_json(T1, T2, block={"schema": "other", "claims": []})     # any nested claims list
        self.assertEqual(len(articles._parse_extract(other, skip_semantic=True)["claims"]), 2)
        self.assertEqual(articles._parse_extract(claims_json(T1, T2)), articles._parse_extract(claims_json(T1, T2), skip_semantic=True))

    def test_model_self_report_is_kept_but_never_used(self) -> None:
        text = "The probe is 20 billion kilometres away. It was launched in 1977."
        quote = "The probe is 20 billion kilometres away."
        block = {"schema": S, "claims": [entry(quote, "atomic",
            sub("The probe is 20 billion kilometres away from Earth.", [quote], role="whole", grounding_status="directly_grounded"),
            grounding_status="directly_grounded", verified=True, confidence=0.99)]}
        with flags(cu="on", semantic="on"):
            snap, _ = run_article(text, FakeLLM(claims_json(quote, block=block)))
        rec = by_candidate(snap)["c1"]
        self.assertEqual(rec["atomic_subclaims"][0]["grounding_status"], "unsupported_normalization")
        self.assertEqual(rec["grounding_status"], "unsupported_normalization")
        report = rec["model_self_report"]
        self.assertFalse(report["used"])
        fields = {d["field"] for d in report["disagreements"]}
        self.assertTrue({"grounding_status", "verified", "subclaims[0].grounding_status"} <= fields)
        self.assertEqual(rec["field_provenance"]["atomic_subclaims"], "semantic_validated")
        self.assertIn("NOT independently verified", snap["claim_understanding"]["field_origins"]["semantic_validated"])

    def test_pdf_offsets_and_pages_survive_the_full_chain(self) -> None:
        page1 = "The Fjord Trust was founded in 2004. "
        text = page1 + "It manages 30 reserves, and it employs 12 rangers."
        document = {"ok": True, "kind": "pdf", "filename": "trust.pdf", "text": text, "pages": [
            {"page": 1, "char_start": 0, "char_end": len(page1), "method": "text"},
            {"page": 2, "char_start": len(page1), "char_end": len(text), "method": "text"}]}
        with flags(cu="on", semantic="on"):
            snap, _ = run_article(text, FakeLLM(claims_json(T1, T2, normalized=T2N, block=TRUST_BLOCK)), document=document)
        records = by_candidate(snap)
        first, compound = records["c1"], records["c2"]
        self.assertEqual(first["source_spans"][0]["pages"], [1])
        self.assertEqual(compound["source_spans"][0]["pages"], [2])
        for record in (first, compound):
            span = record["source_spans"][0]
            self.assertEqual(text[span["start"]:span["end"]], record["source_text"])
        for s in compound["atomic_subclaims"]:
            span = s["source_spans"][0]
            self.assertEqual(text[span["start"]:span["end"]], s["source_text"])
            self.assertEqual(span["pages"], [2])
            self.assertEqual(s["context_spans"][0]["pages"], [1])
        candidate = next(c for c in snap["candidates"] if c["id"] == "c2")
        self.assertEqual(candidate["source_ranges"][0], [compound["source_spans"][0]["start"], compound["source_spans"][0]["end"]])

    def test_understanding_failures_keep_every_extracted_claim(self) -> None:
        with flags():
            baseline, baseline_saved = run_article(TRUST, FakeLLM(claims_json(T1, T2, normalized=T2N)))
        for target in ("understand_candidates", "intake_semantic"):
            with self.subTest(target), flags(cu="on", semantic="on"), \
                    mock.patch.object(cu, target, side_effect=RuntimeError("boom")):
                snap, saved = run_article(TRUST, FakeLLM(claims_json(T1, T2, normalized=T2N, block=TRUST_BLOCK)))
            self.assertEqual(snap["status"], "extracted")
            self.assertEqual(snap["candidates"], baseline["candidates"])
            self.assertEqual(saved["candidates"], baseline_saved["candidates"])
            result = snap["claim_understanding"]
            if target == "understand_candidates":
                self.assertEqual((result["status"], result["claims"]), ("failed", []))
            else:
                self.assertEqual(result["semantic_response"]["status"], "malformed")
                self.assertEqual(result["semantic_response"]["claims_with_validated_semantics"], 0)


# --------------------------------------------------------------------------- semantic safety, full chain
SAFETY = [
    # name, article, quote, semantic entry builder, checks(record)
    ("same_span_several_facts",
     "The 40-year-old Marlow Bridge, the county's only toll crossing, closed in 2019.",
     "The 40-year-old Marlow Bridge, the county's only toll crossing, closed in 2019.",
     lambda q: entry(q, "and", sub("The Marlow Bridge is 40 years old.", [q]),
                     sub("The Marlow Bridge is the county's only toll crossing.", [q]),
                     sub("The Marlow Bridge closed in 2019.", [q])),
     lambda t, r: (t.assertEqual(len({s["claim_id"] for s in r["atomic_subclaims"]}), 3),
                   t.assertEqual(r["decomposition_status"], "decomposed_complete"),
                   t.assertTrue(all(s["source_spans"][0]["start"] == r["source_spans"][0]["start"] for s in r["atomic_subclaims"])))),
    ("entity_ambiguity_kept",
     "Kestrel 1 and Kestrel 2 left the bay in May. On June 2, it crossed the strait.",
     "On June 2, it crossed the strait.",
     lambda q: entry(q, "atomic", sub("On June 2, Kestrel 1 crossed the strait.", [q], role="whole",
                     context=[{"quote": "Kestrel 1 and Kestrel 2 left the bay in May.", "resolves": "it", "resolved_to": "Kestrel 1"}])),
     lambda t, r: (t.assertEqual(r["atomic_subclaims"][0]["grounding_status"], "requires_context"),
                   t.assertFalse(r["atomic_subclaims"][0]["independently_verifiable"]),
                   t.assertEqual(r["grounding_status"], "requires_context"))),
    ("temporal_range_dropped",
     "Between 2010 and 2015, the population of Halden grew by 4 percent.",
     "Between 2010 and 2015, the population of Halden grew by 4 percent.",
     lambda q: entry(q, "atomic", sub("The population of Halden grew by 4 percent.", ["the population of Halden grew by 4 percent"], role="whole")),
     lambda t, r: (t.assertEqual(r["decomposition_status"], "decomposed_incomplete"),
                   t.assertIn("decomposition_temporal_qualifier_omitted", codes(r)))),
    ("numeric_qualifier_changed",
     "The reservoir holds more than 40 million litres.",
     "The reservoir holds more than 40 million litres.",
     lambda q: entry(q, "atomic", sub("The reservoir holds 40 million litres.", [q], role="whole")),
     lambda t, r: (t.assertEqual(r["grounding_status"], "meaning_changing_normalization"),
                   t.assertIn("numeric_qualifier_changed", codes(r["atomic_subclaims"][0])))),
    ("negation_reversed",
     "The council did not approve the budget, and the mayor resigned.",
     "The council did not approve the budget, and the mayor resigned.",
     lambda q: entry(q, "and", sub("The council approved the budget.", ["The council did not approve the budget"]),
                     sub("The mayor resigned.", ["the mayor resigned"])),
     lambda t, r: (t.assertEqual(r["grounding_status"], "meaning_changing_normalization"),
                   t.assertIn("negation_changed", codes(r["atomic_subclaims"][0])))),
    ("quantifier_lost_in_split",
     "Halden has the only iron bridge in the county, and it opened in 1890.",
     "Halden has the only iron bridge in the county, and it opened in 1890.",
     lambda q: entry(q, "and", sub("Halden has an iron bridge in the county.", ["Halden has the only iron bridge in the county"]),
                     sub("Halden's iron bridge opened in 1890.", ["it opened in 1890"],
                         context=[{"quote": "Halden has the only iron bridge in the county", "resolves": "it", "resolved_to": "iron bridge"}])),
     lambda t, r: (t.assertIn("decomposition_quantifier_dropped", codes(r)),
                   t.assertEqual(r["grounding_status"], "meaning_changing_normalization"))),
    ("comparison_baseline_dropped",
     "Rail freight grew faster than road freight in 2023.",
     "Rail freight grew faster than road freight in 2023.",
     lambda q: entry(q, "compare", sub("Rail freight grew fast in 2023.", [q], role="comparison")),
     lambda t, r: (t.assertIn("comparison_dropped", codes(r["atomic_subclaims"][0])),
                   t.assertIn("decomposition_comparison_dropped", codes(r)),
                   t.assertEqual(r["grounding_status"], "meaning_changing_normalization"))),
    ("conditional_split_asserted",
     "If the levy passes, the library will open on Sundays.",
     "If the levy passes, the library will open on Sundays.",
     lambda q: entry(q, "if", sub("The levy passes.", ["the levy passes"], role="condition", asserted=True),
                     sub("The library will open on Sundays.", ["the library will open on Sundays"], role="consequent", asserted=True)),
     lambda t, r: (t.assertEqual(r["decomposition_status"], "decomposition_rejected"),
                   t.assertIn("split_changes_assertion", codes(r)),
                   t.assertTrue(all(not s["asserted"] and not s["independently_verifiable"] for s in r["atomic_subclaims"])))),
    ("causal_flattened_to_and",
     "The mill closed because demand for wool fell.",
     "The mill closed because demand for wool fell.",
     lambda q: entry(q, "and", sub("The mill closed.", ["The mill closed"]), sub("Demand for wool fell.", ["demand for wool fell"])),
     lambda t, r: t.assertIn("logical_cue_unaccounted", codes(r))),
    ("causal_kept",
     "The mill closed because demand for wool fell.",
     "The mill closed because demand for wool fell.",
     lambda q: entry(q, "because", sub("The mill closed.", ["The mill closed"], role="effect"),
                     sub("Demand for wool fell.", ["demand for wool fell"], role="cause")),
     lambda t, r: (t.assertEqual(r["logical_structure"]["operator"], "because"),
                   t.assertNotIn("logical_cue_unaccounted", codes(r)),
                   t.assertEqual(cu.aggregate("because", ["supported", "supported"])["label"], "insufficient_evidence"))),
    ("analogy_literalized",
     "The canopy works like having a roof over the whole field.",
     "The canopy works like having a roof over the whole field.",
     lambda q: entry(q, "atomic", sub("The canopy is a roof over the whole field.", [q], role="whole")),
     lambda t, r: (t.assertIn("analogy_literalized", codes(r["atomic_subclaims"][0])),
                   t.assertEqual(r["grounding_status"], "meaning_changing_normalization"))),
    ("unsupported_reference_point",
     "The probe is 20 billion kilometres away.",
     "The probe is 20 billion kilometres away.",
     lambda q: entry(q, "atomic", sub("The probe is 20 billion kilometres away from Earth.", [q], role="whole")),
     lambda t, r: (t.assertIn("unsupported_addition", codes(r["atomic_subclaims"][0])),
                   t.assertFalse(r["atomic_subclaims"][0]["independently_verifiable"]))),
    ("decomposition_incomplete",
     "The trust manages 30 reserves and employs 12 rangers.",
     "The trust manages 30 reserves and employs 12 rangers.",
     lambda q: entry(q, "and", sub("The trust manages 30 reserves.", ["The trust manages 30 reserves"])),
     lambda t, r: (t.assertEqual(r["decomposition_status"], "decomposed_incomplete"),
                   t.assertTrue(any(c.startswith("decomposition_") for c in codes(r))))),
]


class SemanticSafetyTests(unittest.TestCase):
    def test_deterministic_checks_override_the_semantic_block(self) -> None:
        for name, text, quote, build, check in SAFETY:
            with self.subTest(name), flags(cu="on", semantic="on"):
                block = {"schema": S, "claims": [build(quote)]}
                fake = FakeLLM(claims_json(quote, block=block))
                snap, _ = run_article(text, fake)
                self.assertEqual(len(fake.requests), 1)
                self.assertEqual([c["source_quote"] for c in snap["candidates"]], [quote])   # claim kept as extracted
                record = by_candidate(snap)["c1"]
                self.assertEqual(record["semantic"]["status"], "validated", record["semantic"])
                self.assertNotIn("verdict", json.dumps(record))
                check(self, record)


# --------------------------------------------------------------------------- verdicts unchanged
def _judge_supported(system: str, user: str) -> str:
    span = injection.packet_from_user(user)["supplied_spans"][0]
    return json.dumps({"verdict": "supported", "explanation": "The page states it.", "evidence_refs": [span], "limitations": []})


SENTENCE = "RFC 2606 reserves example.com for documentation."


def _page(url: str) -> dict:
    return {"http_status": 200, "final_url": url, "raw": f"<html><title>RFC</title><body><p>{SENTENCE}</p></body></html>",
            "truncated": False, "error": None}


def _search(query: str, limit: int):
    return [{"url": "https://example.com/rfc2606", "title": "RFC 2606", "quote": "snippet"}], None


class Counting:
    def __init__(self, fn):
        self.fn, self.calls = fn, 0

    def __call__(self, *a, **k):
        self.calls += 1
        return self.fn(*a, **k)


def _wait_job(app, job_id):
    for _ in range(800):
        view = app.snapshot(job_id)
        if view["status"] != "running":
            return view
        time.sleep(0.01)
    raise AssertionError("job stayed running")


def _wait_article(app, article_id):
    for _ in range(800):
        view = app.articles.snapshot(article_id)
        if view["status"] != "running":
            return view
        time.sleep(0.01)
    raise AssertionError("article stayed running")


_STAMP = __import__("re").compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[+-]\d{2}:\d{2}|Z)?")


def _stable(value, top=True):
    """The view without run ids, wall-clock stamps and the experimental block (they differ run to run)."""
    if isinstance(value, dict):
        drop = {"id", "claim_understanding"} if top else set()
        return {k: _stable(v, False) for k, v in value.items()
                if k not in drop and not k.endswith("_at") and not k.endswith("_id")}
    if isinstance(value, list):
        return [_stable(v, False) for v in value]
    if isinstance(value, str):
        return _STAMP.sub("<time>", value)
    return value


class VerdictAndUserPathTests(unittest.TestCase):
    def _app(self, root, judge, extract=None):
        return check_server.App(search=_search, getter=_page, complete=judge, extract=extract,
                                jobs_dir=root / "jobs", cache_dir=root / "pages", sleeper=lambda s: None, rng=lambda: 0)

    def test_typed_claim_parity_and_stored_understanding(self) -> None:
        views, calls = {}, {}
        for name, setting in (("off", {}), ("on", {"cu": "on", "semantic": "on"})):
            judge = Counting(_judge_supported)
            with tempfile.TemporaryDirectory() as tmp, flags(**setting), no_network() as guard:
                root = Path(tmp)
                app = self._app(root, judge)
                job = app.start(SENTENCE)
                views[name] = _wait_job(app, job["id"])
                calls[name] = judge.calls
                if name == "on":
                    restored = self._app(root, judge)
                    views["restored"] = restored.snapshot(job["id"])
                self.assertEqual(guard.attempts, [])
        self.assertEqual(calls["off"], calls["on"])                         # no extra model call
        self.assertEqual(views["off"]["verdict"], "supported")
        self.assertEqual(_stable(views["off"]), _stable(views["on"]))       # verdict, evidence, view: identical
        self.assertNotIn("claim_understanding", views["off"])
        result = views["on"]["claim_understanding"]
        self.assertEqual(views["restored"]["claim_understanding"], result)  # stored and read back
        self.assertEqual((result["status"], result["source_kind"], result["span_basis"]), ("ok", "user_claim", "typed_text"))
        self.assertEqual(result["semantic_response"]["status"], "not_requested")
        self.assertEqual(result["semantic_response"]["model_calls_added"], 0)
        record = result["claims"][0]
        self.assertEqual(record["source"]["kind"], "user_claim")
        self.assertEqual(record["source_spans"][0]["start"], 0)
        self.assertEqual(record["source_spans"][0]["end"], len(SENTENCE))
        self.assertNotIn("pages", record["source_spans"][0])                # no invented article or PDF page
        self.assertEqual(result["uncovered_material_facts"], [])

    def test_typed_claim_with_an_open_reference_stays_requires_context(self) -> None:
        result = cu.understand_user_claim("It grew by 5 percent in 2020.")
        self.assertEqual(result["claims"][0]["grounding_status"], "requires_context")
        self.assertEqual(result["claims"][0]["context_spans"], [])

    def test_typed_claim_understanding_failure_does_not_change_the_check(self) -> None:
        judge = Counting(_judge_supported)
        with tempfile.TemporaryDirectory() as tmp, flags(cu="on"), no_network(), \
                mock.patch.object(cu, "understand_user_claim", side_effect=RuntimeError("boom")):
            app = self._app(Path(tmp), judge)
            view = _wait_job(app, app.start(SENTENCE)["id"])
        self.assertEqual(view["verdict"], "supported")
        self.assertEqual((view["claim_understanding"]["status"], view["claim_understanding"]["claims"]), ("failed", []))

    def test_article_check_verdicts_are_identical_with_understanding_on(self) -> None:
        def extract(text, repair):
            return {"claims": [{"source_quote": SENTENCE, "normalized_claim": SENTENCE, "category": "checkable_fact",
                                "missing_context": []}]}
        results = {}
        for name, setting in (("off", {}), ("on", {"cu": "on"})):
            judge = Counting(_judge_supported)
            with tempfile.TemporaryDirectory() as tmp, flags(**setting), no_network() as guard:
                app = self._app(Path(tmp), judge, extract=extract)
                article = _wait_article(app, app.articles.start_extract(SENTENCE)["id"])
                app.articles.start_check(article["id"], [c["id"] for c in article["candidates"]], {})
                done = _wait_article(app, article["id"])
                self.assertEqual(guard.attempts, [])
            results[name] = (done, judge.calls)
        off, on = results["off"][0], results["on"][0]
        self.assertEqual(results["off"][1], results["on"][1])
        self.assertEqual([c["verdict"] for c in off["claims"]], ["supported"])
        self.assertEqual([c["verdict"] for c in on["claims"]], [c["verdict"] for c in off["claims"]])
        self.assertEqual([_stable(c) for c in on["claims"]], [_stable(c) for c in off["claims"]])
        self.assertIn("claim_understanding", on)
        self.assertNotIn("claim_understanding", off)


if __name__ == "__main__":
    unittest.main()
