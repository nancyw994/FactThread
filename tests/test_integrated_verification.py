"""Integrated Verification V1 / 1.1 stabilization (FACTTHREAD_INTEGRATED_VERIFICATION, default off).

Two kinds of tests, kept apart:
* SYNTHETIC (public, under no_network): pages, search hits and judge replies are fixtures written for these tests and
  pass through the real Evidence-ID judge path. Passing shows wiring and deterministic rules, NOT that the changed
  prompt makes a real model answer this way.
* DETERMINISTIC ON FROZEN ARTIFACTS (@private): the frozen t204u live pages/hits/replies (t210u snapshot, read-only).
  Recorded replies are re-adjudicated with the new deterministic rules; the model never saw the integrated prompt."""

from __future__ import annotations

import copy
import glob
import json
import os
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "pipeline"), str(ROOT / "tests")]

import acquire_url  # noqa: E402
import evidence_ids  # noqa: E402
import evidence_reasoning as er  # noqa: E402
import integrated_verification as iv  # noqa: E402
from network_guard import NoNetworkTestCase  # noqa: E402
from private_data import private  # noqa: E402

ON = {iv.ENV: "on"}
FILL = ("\n\nSeismologists track these events with a dense network of stations across the region and publish catalog "
        "updates every month.")
QCLAIM = "Quakeland has a magnitude 8 earthquake every 14 years on average."
OFFICIAL = "https://www.usgs.gov/quakeland"
NEWS = "https://news.example.com/quake"
BLOG = "https://blog.example.org/quake"


def pages_quake():
    return {
        OFFICIAL: ("Quakeland seismic hazard", "Quakeland seismic hazard overview." + FILL +
                   "\n\nSince 1900, Quakeland has had an average of:\n\nOne great earthquake (magnitude 8 or larger) every "
                   "13 years in Quakeland." + FILL),
        NEWS: ("Quake news", "Local news." + FILL + "\n\nA magnitude 8 earthquake strikes Quakeland about every 13 years, "
               "experts say." + FILL),
    }


class Fetch:
    def __init__(self, pages):
        self.pages, self.urls = pages, []

    def __call__(self, url):
        self.urls.append(url)
        t, b = self.pages.get(url, ("", ""))
        if not b:
            return acquire_url._page(url, url, "t", 404, "", False, "fetch_failed", "HTTP 404")
        return acquire_url._page(url, url, "2026-12-04T00:00:00Z", 200, b, False, "ok", None, title=t)


class Search:
    def __init__(self, hits_for=None, pages=None):
        self.queries, self.hits_for, self.pages = [], hits_for, pages or {}

    def __call__(self, q, limit):
        self.queries.append(q)
        if self.hits_for:
            return self.hits_for(q)[:limit], None
        return [{"title": t, "url": u, "quote": b[:100]} for u, (t, b) in self.pages.items()][:limit], None


def packet_ids(user):
    """evidence_id -> source url, read from the model packet the judge would see."""
    srcs = dict(re.findall(r'"source_id": "(src_[0-9a-f]+)", "url": "([^"]+)"', user))
    return {e: srcs.get(s) for e, s in re.findall(r'"evidence_id": "(ev_[0-9a-f]+|E[0-9]+)", "source_id": "(src_[0-9a-f]+)"', user)}


def unit(uid, text, relation, ev, **kw):
    return {"id": uid, "text": text, "material": True, "relation": relation, "evidence_ids": ev, **kw}


def reply(verdict, units, ev, diagnostics=None):
    return json.dumps({"verdict": verdict, "attribution_check": "not_applicable", "content_check": verdict,
                       "explanation": "synthetic", "evidence_ids": ev, "limitations": [], "verification_units": units,
                       **({"diagnostics": diagnostics} if diagnostics else {})})


class Scripted:
    """complete(system, user): ``script`` is a list of functions (ids_by_url) -> reply text, one per call."""

    def __init__(self, *script):
        self.script, self.calls = list(script), []

    def __call__(self, system, user):
        self.calls.append({"system": system, "user": user})
        ids = packet_ids(user)
        by_url = {}
        for e, u in ids.items():
            by_url.setdefault(u, []).append(e)
        return self.script[len(self.calls) - 1](by_url)


def run(claim, pages, complete, plan=None, input_url=None, search=None, **kw):
    search = search or Search(pages=pages)
    fetch = Fetch(pages)
    out = iv.verify({"claim_id": "t", "claim": claim}, plan, search=search, fetch=fetch, complete=complete,
                    input_source_url=input_url, env=ON, **kw)
    return out, search, fetch


# =============================================================================================== flag / baseline
class FlagAndBaselineTests(NoNetworkTestCase):
    def test_default_off_and_refuses(self):
        self.assertFalse(iv.enabled({}))
        self.assertFalse(iv.enabled({iv.ENV: "off"}))
        self.assertTrue(iv.enabled({iv.ENV: "on"}))
        with self.assertRaises(RuntimeError):
            iv.verify({"claim": QCLAIM}, None, search=Search(), fetch=Fetch({}), complete=None, env={})

    def test_no_shipped_module_imports_the_integrated_path(self):
        # Product wiring (t224u, branch product/integrated-1.1-ui): exactly one module, web/integrated_product.py, may name
        # it, and only as one lazy import inside _iv(), reached only with FACTTHREAD_UI_INTEGRATED_VERIFICATION on
        # (tests/test_integrated_product.py). Nothing in pipeline/ or scripts/ and no other web module names it.
        import ast

        for f in [*(ROOT / "pipeline").glob("*.py"), *(ROOT / "web").glob("*.py"), *(ROOT / "scripts").glob("*.py")]:
            # external_search.py / eval_search_ab.py (t237u): the Tavily adapter and its evaluation harness are part of the experimental
            # integrated path (they import its exception classes, lazily); nothing else may name it.
            # integrated_verification_candidate.py (t245u): the candidate copy, imported only by integrated_product._iv()
            if f.name in ("integrated_verification.py", "integrated_verification_candidate.py", "integrated_product.py",
                          "external_search.py", "eval_search_ab.py") \
                    and f.parent.name in ("pipeline", "web"):
                continue
            if f.name == "replay_candidate.py" and f.parent.name == "scripts":   # t245u offline replay harness (no network, no model)
                continue
            self.assertNotRegex(f.read_text(encoding="utf-8"), r"\bintegrated_verification\b", f.name)
        tree = ast.parse((ROOT / "web" / "integrated_product.py").read_text(encoding="utf-8"))
        hits = []
        for fn in ast.walk(tree):
            if isinstance(fn, ast.FunctionDef):
                for node in ast.walk(fn):
                    if isinstance(node, (ast.Import, ast.ImportFrom)) and any(
                            "integrated_verification" in (a.name or "") for a in node.names) or (
                            isinstance(node, ast.ImportFrom) and "integrated_verification" in (node.module or "")):
                        hits.append(fn.name)
        top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))
               and any("integrated_verification" in a.name for a in n.names)]
        self.assertEqual((sorted(set(hits)), top), (["_iv"], []))   # t245u: _iv imports the 1.1 or the candidate module

    def test_prompt_delta_applied_once_and_base_prompt_untouched(self):
        base = evidence_ids.system_prompt(env={evidence_ids.UNITS_ENV: "on"})
        for old, _new in iv.INTEGRATED_DELTA:
            self.assertEqual(base.count(old), 1, old[:40])
        s = iv.system_prompt()
        self.assertIn(iv.VERSION, s)
        self.assertEqual(s.count("There is no fixed numerical tolerance"), 1)
        self.assertIn('"consistency":"exact|approximate|scope_differs|discrepant|not_addressed"', s)
        self.assertNotIn(iv.VERSION, evidence_ids.system_prompt())
        self.assertNotIn(iv.VERSION, evidence_ids.system_prompt(env={evidence_ids.UNITS_ENV: "on"}))


# =============================================================================================== 1. retrieval
class RetrievalTests(NoNetworkTestCase):
    def test_engine_error_keeps_other_engines_hits_and_never_uses_wikipedia(self):
        calls = []

        class FakeDDGS:
            def text(self, q, region, safesearch, max_results, backend):
                calls.append((backend, region))
                if backend == "duckduckgo":
                    raise RuntimeError("DNSError: wt.wikipedia.org no records")
                return [{"title": "a", "href": "https://a.example/1", "body": "x"}]

        s = iv.IntegratedSearch(lambda: FakeDDGS())
        hits, err = s("q", 5)
        self.assertIsNone(err)
        self.assertEqual([h["url"] for h in hits], ["https://a.example/1"])
        self.assertTrue(all(b not in iv.EXCLUDED_BACKENDS and r == "us-en" for b, r in calls))
        self.assertEqual(s.calls[0]["engines"][0]["status"], "error")
        self.assertEqual(s.attempts, iv.MAX_ENGINES_PER_QUERY)

    def test_wt_region_rejected_and_rate_limited_engines_are_benched_not_retried(self):
        with self.assertRaises(ValueError):
            iv.IntegratedSearch(lambda: None, region="wt-wt")

        class Limited:
            def text(self, *a, **k):
                raise RuntimeError("202 Ratelimit")

        s = iv.IntegratedSearch(lambda: Limited())
        with self.assertRaises(iv.SearchRateLimited):
            s("q", 5)
        self.assertEqual(s.attempts, len(iv.SEARCH_BACKENDS))          # each engine once, none retried
        with self.assertRaises(iv.SearchRateLimited):
            s("q2", 5)
        self.assertEqual(s.attempts, len(iv.SEARCH_BACKENDS))          # benched engines are not called again

        class OneLimited:
            def text(self, q, region, safesearch, max_results, backend):
                if backend == "duckduckgo":
                    raise RuntimeError("202 Ratelimit")
                return [{"title": "t", "href": f"https://{backend}.example/1", "body": "b"}]
        s = iv.IntegratedSearch(lambda: OneLimited())
        hits, err = s("q", 2)
        self.assertIsNone(err)
        self.assertIn("duckduckgo", s.benched)
        s("q2", 2)
        self.assertNotIn("duckduckgo", [e["backend"] for e in s.calls[1]["engines"]])

    def test_all_engines_empty_is_an_error_not_hits(self):
        class Empty:
            def text(self, *a, **k):
                return []

        hits, err = iv.IntegratedSearch(lambda: Empty())("q", 5)
        self.assertEqual(hits, [])
        self.assertIn("found nothing", err)

    def test_allocation_round_robin_and_input_seed(self):
        q1 = [{"url": f"https://a.example/{i}"} for i in range(5)]
        q2 = [{"url": "https://b.example/0"}, {"url": "https://a.example/0"}]
        alloc = iv.allocate_candidates([("q1", q1), ("q2", q2)], total=3)
        self.assertEqual([c["url"] for c in alloc], ["https://a.example/0", "https://b.example/0", "https://a.example/1"])
        seeded = iv.seed_input(alloc, "https://a.example/1")
        self.assertEqual(seeded[0]["url"], "https://a.example/1")
        self.assertEqual(seeded[0]["seeded"], "input_source_url")
        self.assertEqual(len(seeded), 3)

    def test_pdf_read_through_sandboxed_ingest_and_unreadable_reported(self):
        good = (ROOT / "tests/fixtures/documents/text_two_pages.pdf").read_bytes()
        bad = (ROOT / "tests/fixtures/documents/malformed.pdf").read_bytes()
        f = iv.IntegratedFetch(lambda u: {"http_status": 200, "final_url": u, "raw_bytes": good if "good" in u else bad,
                                          "content_type": "application/pdf", "error": None, "truncated": False})
        g = f("https://x.example/good.pdf")
        self.assertEqual((g["fetch_status"], g["document_kind"]), ("ok", "pdf"))
        self.assertIn("Harbor Lights Festival", g["body"])
        self.assertEqual(g["pdf"]["page_count"], 2)
        b = f("https://x.example/bad.pdf")
        self.assertEqual(b["fetch_status"], "unreadable_document")
        self.assertIn("PDF could not be read", b["error"])

    def test_html_goes_through_shipped_extraction(self):
        html = b"<html><head><title>T</title></head><body><p>Alpha beta gamma delta epsilon zeta eta theta.</p></body></html>"
        f = iv.IntegratedFetch(lambda u: {"http_status": 200, "final_url": u, "raw": html.decode(), "raw_bytes": html,
                                          "content_type": "text/html", "error": None, "truncated": False})
        p = f("https://x.example/page")
        self.assertEqual(p["document_kind"], "html")
        self.assertIn("Alpha beta gamma", p["body"])

    def test_input_document_is_seeded_fetched_and_unreadable_reported(self):
        pages = pages_quake()
        out, _s, fetch = run(QCLAIM, pages, None, input_url="https://input.example/missing.pdf")
        self.assertEqual(fetch.urls[0], "https://input.example/missing.pdf")
        self.assertEqual(out["round1"]["unreadable"][0]["url"], "https://input.example/missing.pdf")
        self.assertEqual(out["investigation"]["stop"], "judge_not_available")
        self.assertEqual(out["accounting"]["initial_judge"], 0)


# =============================================================================================== reading
class ReadingTests(NoNetworkTestCase):
    def test_statistical_header_kept_with_list_item(self):
        body = pages_quake()[OFFICIAL][1]
        start = body.index("One great earthquake")
        ns, added = iv.expand_context(body, start, start + 40)
        self.assertEqual(added, ["Since 1900, Quakeland has had an average of:"])
        self.assertEqual(body[ns:].split("\n")[0], "Since 1900, Quakeland has had an average of:")

    def test_ordinary_paragraph_not_widened(self):
        body = "A long first paragraph that is just narrative text and ends with a period." + "\n\n" + "Second paragraph."
        self.assertEqual(iv.expand_context(body, body.index("Second"), len(body))[1], [])


# =============================================================================================== 2/4. judge
def approx_supported(by_url):
    e = by_url[OFFICIAL][0]
    return reply("supported", [unit("U1", "Quakeland has a magnitude 8 earthquake every 14 years on average", "supported", [e],
                                    kind="number", consistency="approximate", material_difference=False,
                                    note="13 vs 14 years: the claim says on average; same catalog scope")], [e],
                 {"approximation": ["catalog gives every 13 years; claim says 14 on average"]})


class JudgeTests(NoNetworkTestCase):
    def test_approximation_supported_with_diagnostic(self):
        c = Scripted(approx_supported)
        out, _s, _f = run(QCLAIM, pages_quake(), c)
        self.assertEqual(out["label"], "supported", out["verification"]["adjudication"]["reasons"])
        self.assertTrue(out["verification"]["adjudication"]["diagnostics"]["approximation"])
        self.assertIn(iv.GUIDANCE_BEGIN, c.calls[0]["user"])
        self.assertEqual(c.calls[0]["system"], iv.system_prompt())
        self.assertEqual(out["accounting"]["initial_judge"], 1)
        self.assertEqual(out["investigation"]["stop"], "settled")

    def test_refuted_without_materiality_fields_is_withheld(self):
        def r(by_url):
            e = by_url[OFFICIAL][0]
            return reply("refuted", [unit("U1", "Quakeland has a magnitude 8 earthquake every 14 years on average", "contradicted", [e])], [e])
        out, _s, _f = run(QCLAIM, pages_quake(), Scripted(r, r), max_rounds=0)
        self.assertEqual(out["label"], "insufficient_evidence")
        self.assertTrue(any(x.startswith("contradiction_materiality_not_assessed") for x in out["verification"]["adjudication"]["reasons"]))

    def test_refuted_marked_approximate_is_not_material(self):
        def r(by_url):
            e = by_url[OFFICIAL][0]
            return reply("refuted", [unit("U1", "Quakeland has a magnitude 8 earthquake every 14 years on average", "contradicted", [e],
                                          kind="number", consistency="approximate", material_difference=False)], [e])
        out, _s, _f = run(QCLAIM, pages_quake(), Scripted(r), max_rounds=0)
        self.assertEqual(out["label"], "insufficient_evidence")
        self.assertTrue(any(x.startswith("contradiction_not_material") for x in out["verification"]["adjudication"]["reasons"]))

    def test_material_contradiction_needs_the_same_provenance_as_support(self):
        def from_news(by_url):
            e = by_url[NEWS][0]
            return reply("refuted", [unit("U1", "Quakeland has a magnitude 8 earthquake every 14 years on average", "contradicted", [e],
                                          kind="number", consistency="discrepant", material_difference=True)], [e])
        out, _s, _f = run(QCLAIM, pages_quake(), Scripted(from_news), max_rounds=0)
        self.assertEqual(out["label"], "insufficient_evidence")
        self.assertTrue(any(x.startswith("evidence_not_sufficient_for_contradiction") for x in out["verification"]["adjudication"]["reasons"]))

        def from_official(by_url):
            e = by_url[OFFICIAL][0]
            return reply("refuted", [unit("U1", "Quakeland has a magnitude 8 earthquake every 14 years on average", "contradicted", [e],
                                          kind="number", consistency="discrepant", material_difference=True)], [e])
        out, _s, _f = run(QCLAIM, pages_quake(), Scripted(from_official), max_rounds=0)
        self.assertEqual(out["label"], "refuted", out["verification"]["adjudication"]["reasons"])

    def test_component_coverage_is_a_diagnostic_not_a_gate(self):
        # 1.1: keyword coverage of claim components is reported, never used to withhold the judge's verdict.
        def partial(by_url):
            e = by_url[OFFICIAL][0]
            return reply("supported", [unit("U1", "Quakeland has a magnitude 8 earthquake", "supported", [e],
                                            kind="fact", consistency="exact", material_difference=False)], [e])
        out, _s, _f = run(QCLAIM, pages_quake(), Scripted(partial), max_rounds=0)
        adj = out["verification"]["adjudication"]
        self.assertEqual(out["label"], "supported", adj["reasons"])
        self.assertFalse(adj["coverage"]["gate"])
        self.assertIn("N:14", adj["coverage"]["not_in_decisive_units"])
        self.assertFalse(any("cover" in r for r in adj["reasons"]))

    def test_unknown_enum_makes_units_invalid(self):
        def bad(by_url):
            e = by_url[OFFICIAL][0]
            return reply("supported", [unit("U1", "Quakeland has a magnitude 8 earthquake every 14 years on average", "supported", [e],
                                            kind="number", consistency="roughly", material_difference=False)], [e])
        out, _s, _f = run(QCLAIM, pages_quake(), Scripted(bad), max_rounds=0)
        self.assertEqual(out["semantic"]["units"]["status"], "invalid")
        self.assertEqual(out["label"], "insufficient_evidence")

    def test_unlisted_evidence_id_rejected_by_shipped_gate(self):
        def forged(_by_url):
            return reply("supported", [unit("U1", QCLAIM, "supported", ["ev_0000000000000000"])], ["ev_0000000000000000"])
        out, _s, _f = run(QCLAIM, pages_quake(), Scripted(forged), max_rounds=0)
        self.assertEqual(out["semantic"]["status"], "validation_failed")
        self.assertEqual(out["label"], "insufficient_evidence")


# =============================================================================================== 3. provenance
class ProvenanceTests(NoNetworkTestCase):
    def test_org_keys_and_host_labels(self):
        self.assertIn("bls", iv.org_keys("U.S. Bureau of Labor Statistics"))
        self.assertEqual(iv.org_keys("National Institutes of Health (NIH) news release"), {"nih"})
        self.assertEqual(iv.org_keys("Robert F. Kennedy, Jr."), set())
        self.assertEqual(iv.host_labels("https://www.bls.gov/x"), {"bls"})

    def _rd(self, specs, spans):
        pages, sources = {}, []
        for sid, url, body, inp in specs:
            pages[sid] = {"source_id": sid, "final_url": url, "body": body, "provenance": "input_document" if inp else "x"}
            sources.append(iv._source_row(pages[sid], er._policy()))
        return {"sources": sources, "pages": pages, "spans": spans}

    def test_speaker_own_domain_establishes_attribution(self):
        plan = {"primary": {"speaker": "U.S. Bureau of Labor Statistics", "speaker_basis": "claim_text"}}
        rd = self._rd([("s1", "https://www.bls.gov/news.release/x.htm", "Payroll rose.", False)], [])
        rows = iv.classify_sources(rd, plan, {"s1": "Payroll rose."})
        self.assertEqual(rows[0]["class"], "speaker_own")
        self.assertTrue(iv.sufficiency(rows, {"s1"}, proposition="attribution")["sufficient"])

    def test_different_domains_copying_text_are_one_group(self):
        text = "Officials said the new reservoir will supply water to two hundred thousand residents starting next spring."
        rd = self._rd([("a", "https://one.example/a", text, False), ("b", "https://two.example/b", text, False)], [])
        rows = iv.classify_sources(rd, None, {"a": text, "b": text})
        self.assertEqual(rows[0]["group"], rows[1]["group"])
        self.assertFalse(iv.sufficiency(rows, {"a", "b"}, proposition="fact")["sufficient"])

    def test_republication_declaring_original(self):
        body = "Date: November 12, 2026\nSource: NIH/Office of the Director\nSummary: study text"
        plan = {"input_source": {"publisher": "National Institutes of Health (NIH) news release"}, "primary": {}}
        rd = self._rd([("r", "https://www.sciencedaily.com/releases/x.htm", body, False)], [])
        rows = iv.classify_sources(rd, plan, {"r": "study text"})
        self.assertEqual(rows[0]["class"], "republication")
        self.assertTrue(rows[0]["republishes_original"])

    def test_input_document_never_independent_for_fact(self):
        plan = {"input_source": {"publisher": "Example Agency"}, "primary": {}}
        rd = self._rd([("i", "https://agency.example/report", "Body.", True)], [])
        rows = iv.classify_sources(rd, plan, {"i": "Body."})
        self.assertTrue(rows[0]["is_input"])
        self.assertFalse(iv.sufficiency(rows, {"i"}, proposition="fact")["sufficient"])


# =============================================================================================== 5. state
QUOTE_CLAIM = "\u201cThis study links two chemicals to a higher risk of disease and demands further investigation."
QPAGE = "https://www.sciencedaily.com/releases/q.htm"


def quote_pages():
    body = ("Date: November 12, 2026\nSource: Example Institute/Office of the Director\n\nSummary: researchers report." + FILL +
            "\n\n\"Families deserve answers,\" said Secretary Jane Q. Public. \"This study links two chemicals to a higher "
            "risk of disease and demands further investigation.\"" + FILL)
    return {QPAGE: ("Study", body)}


def quote_plan():
    return {"original_claim": QUOTE_CLAIM, "primary": {"object_type": "quotation", "speaker": "Jane Q. Public",
                                                       "speaker_basis": "context", "judgment": {"supported_if": "x"}},
            "questions": [{"id": "Q1", "role": "primary", "question": "Did Jane Q. Public say the exact words?", "affects_verdict": True}],
            "unresolved_issues": [{"code": "attribution_not_in_claim_text", "material": True,
                                   "detail": {"speaker": "Jane Q. Public", "basis": "context", "note": "claim names no source"}}],
            "implicit_relations": [], "input_source": {"publisher": "Example Institute news release"}}


class StateTests(NoNetworkTestCase):
    def test_quotation_intent_needs_clarification_and_plan_is_immutable(self):
        plan = quote_plan()
        before = copy.deepcopy(plan)

        def r(by_url):
            e = by_url[QPAGE][0]
            return reply("supported", [
                unit("U1", "The quoted words appear in a record of the statement", "supported", [e], kind="quotation",
                     consistency="exact", material_difference=False),
                unit("U2", "The study links two chemicals to a higher risk of disease", "supported", [e], kind="fact",
                     consistency="exact", material_difference=False)], [e])
        out, _s, _f = run(QUOTE_CLAIM, quote_pages(), Scripted(r), plan=plan, max_rounds=0)
        self.assertEqual(plan, before)
        self.assertEqual(out["label"], "insufficient_evidence")
        self.assertTrue(out["verification"]["adjudication"]["clarification_required"])
        qr = out["quotation_readings"]
        self.assertEqual(qr["quotation_authenticity"]["status"], "verbatim_in_evidence")
        self.assertIn("Secretary Jane Q. Public", qr["attribution"]["speaker_cues_in_evidence"][0])
        self.assertTrue(qr["clarification"]["required"])
        intent = [q for q in out["verification"]["questions"] if q["kind"] == "intent"][0]
        self.assertEqual(intent["status"], "needs_clarification")

    def test_factual_question_resolved_only_by_validated_sufficient_evidence(self):
        plan = {"original_claim": QCLAIM, "primary": {"object_type": "world_fact", "speaker": None, "speaker_basis": "not_applicable"},
                "questions": [{"id": "Q1", "role": "primary", "question": "Recurrence of M8 in Quakeland?", "affects_verdict": True}],
                "unresolved_issues": [], "implicit_relations": [{"relation": "statistical_scope", "lexical_cue": "average", "status": "unresolved"}]}

        def r(by_url):
            e = by_url[OFFICIAL][0]
            return reply("supported", [unit("U1", "Quakeland has a magnitude 8 earthquake every 14 years on average", "supported", [e],
                                            kind="number", consistency="approximate", material_difference=False, serves=["Q1"])], [e])
        out, _s, _f = run(QCLAIM, pages_quake(), Scripted(r), plan=plan)
        q1 = [q for q in out["verification"]["questions"] if q["id"] == "Q1"][0]
        self.assertEqual(q1["status"], "resolved_by_evidence")
        rel = [q for q in out["verification"]["questions"] if q["origin"] == "implicit_relation"][0]
        self.assertEqual(rel["status"], "addressed_by_judge")
        self.assertEqual(plan["questions"][0].get("status"), None)

    def test_plan_for_another_claim_is_ignored(self):
        plan = quote_plan()
        out, _s, _f = run(QCLAIM, pages_quake(), Scripted(approx_supported), plan=plan)
        self.assertFalse(out["plan_used_as_guidance"])
        self.assertTrue(out["notes"])


# =============================================================================================== 6. investigation
class InvestigationTests(NoNetworkTestCase):
    def test_later_reply_cannot_erase_established_relation(self):
        led = iv.EvidenceLedger()
        sp = [{"evidence_id": "ev_a", "source_id": "s", "start": 0, "end": 5, "quote": "hello"}]
        led.merge([unit("U1", "Alpha rose 5 percent", "supported", ["ev_a"]), unit("U2", "Beta fell", "supported", ["ev_a"])], sp, 1)
        led.merge([unit("U1", "Alpha rose 5 percent", "unverified", [])], [], 2)
        self.assertEqual(led.units["U1"]["relation"], "supported")
        self.assertTrue(led.units["U1"]["carried_forward"])
        self.assertTrue(led.units["U2"]["carried_forward"])
        kinds = {e["event"] for e in led.events}
        self.assertIn("later_reply_unverified_kept_earlier_relation", kinds)
        self.assertIn("later_reply_omitted_unit_kept", kinds)
        self.assertEqual(len(led.pins()), 1)

    def test_relation_change_requires_evidence_and_is_recorded(self):
        led = iv.EvidenceLedger()
        led.merge([unit("U1", "Alpha rose 5 percent", "supported", ["ev_a"])], [], 1)
        led.merge([unit("U1", "Alpha rose 5 percent", "contradicted", ["ev_b"])], [], 2)
        self.assertEqual(led.units["U1"]["relation"], "contradicted")
        self.assertEqual(led.events[0]["event"], "relation_changed")

    def test_reused_id_for_a_different_unit_is_not_merged(self):
        led = iv.EvidenceLedger()
        led.merge([unit("U1", "Alpha rose 5 percent", "supported", ["ev_a"])], [], 1)
        led.merge([unit("U1", "Gamma output reached 900 tonnes", "unverified", [])], [], 2)
        self.assertEqual(led.units["U1"]["relation"], "supported")
        self.assertIn("U1@r2", led.units)

    def test_fetched_not_selected_paragraph_found_without_a_request(self):
        body = ("Quakeland overview." + FILL + "\n\nIn 2014 the city hired 8 inspectors for 14 schools." + FILL +
                "\n\nCatalog records show one magnitude 8 earthquake every 14 years on average in Quakeland.")
        page = {"source_id": "s1", "body": body, "fetch_status": "ok"}
        rd = {"passages": [{"source_id": "s1", "start": 0, "end": 19}]}
        gaps = [{"type": "unverified_unit", "unit": "U1", "text": "Quakeland has a magnitude 8 earthquake every 14 years on average"}]
        pins = iv.fetched_not_selected(gaps, rd, [page])
        self.assertEqual(len(pins), 1)
        self.assertTrue(pins[0]["quote"].startswith("Catalog records show"))
        self.assertEqual(body[pins[0]["start"]:pins[0]["end"]], pins[0]["quote"])
        rd["passages"].append({"source_id": "s1", "start": pins[0]["start"], "end": pins[0]["end"]})
        self.assertEqual(iv.fetched_not_selected(gaps, rd, [page]), [])     # already in the packet: nothing to pin

    def test_targeted_queries_come_before_leftover_tokens_and_stay_bounded(self):
        pages = pages_quake()

        def unverified(by_url):
            e = by_url[NEWS][0]
            return reply("insufficient_evidence", [unit("U1", "Quakeland has a magnitude 8 earthquake every 14 years on average",
                                                        "unverified", [], kind="number", consistency="not_addressed",
                                                        material_difference=False)], [e])
        search = Search(hits_for=lambda q: [{"title": "n", "url": NEWS, "quote": "x"}, {"title": "b", "url": BLOG, "quote": "y"},
                                            {"title": "o", "url": OFFICIAL, "quote": "z"}])
        only_news = {NEWS: pages[NEWS], BLOG: ("Blog", "Blog post." + FILL)}
        plan = {"original_claim": QCLAIM, "primary": {"object_type": "world_fact"}, "questions": [], "unresolved_issues": [],
                "implicit_relations": [], "input_source": {"publisher": "Quakeland Geological Survey"}}
        out, s, f = run(QCLAIM, only_news, Scripted(unverified, unverified), plan=plan, search=search)
        step = out["investigation"]["rounds"][0]
        self.assertIn("queries", step, out["investigation"])
        if "queries" in step:
            self.assertIn("Quakeland Geological Survey", step["queries"][0]["query"])
            self.assertNotEqual(step["queries"][0]["gap"], "leftover_tokens")
            self.assertLessEqual(len(step["queries"]), iv.MAX_QUERIES_PER_ROUND)
            self.assertLessEqual(len(step.get("new_urls") or []), iv.MAX_NEW_PAGES_PER_ROUND)
        self.assertLessEqual(out["accounting"]["followup_judge"], iv.MAX_INVESTIGATION_ROUNDS)
        self.assertEqual(out["accounting"]["repair"], 0)


# =============================================================================================== 1.1 stabilization
# SYNTHETIC tests for the t216u stabilization pass. They prove wiring and deterministic rules on fixtures; they do
# not prove how live search engines or a live judge behave.
import types  # noqa: E402
from unittest import mock  # noqa: E402

try:
    import ddgs.http_client as _ddgs_http  # noqa: E402
    from ddgs.engines import ENGINES as _DDGS_ENGINES  # noqa: E402
    from ddgs.engines.duckduckgo import Duckduckgo as _DDG  # noqa: E402
    HAVE_DDGS = True
except Exception:  # noqa: BLE001
    HAVE_DDGS = False

DDG_RESULT_PAGE = ('<html><body><div class="result results_links web-result"><div class="links_main links_deep result__body">'
                   '<h2 class="result__title"><a href="https://x.example/1">Result title</a></h2>'
                   '<a class="result__snippet" href="https://x.example/1">Snippet text</a></div></div></body></html>')
DDG_NO_RESULTS_PAGE = '<html><body><div class="no-results">No results.</div></body></html>'
DDG_CHANGED_LAYOUT = "<html><body>" + "<section class='hit'><h3><a href='https://x.example/2'>T</a></h3></section>" * 20 + "</body></html>"
DDG_CHALLENGE = "<html><body><div class='anomaly-modal'>Unfortunately, bots use DuckDuckGo too.</div></body></html>"


def _http(status, text):
    def request(self, *a, **k):
        return types.SimpleNamespace(status_code=status, text=text, content=text.encode())
    return request


class SearchDiagnosisTests(NoNetworkTestCase):
    def test_engine_call_classification(self):
        c = iv.classify_engine_call
        self.assertEqual(c("duckduckgo", {"rows": [{"href": "https://a.example"}], "status_codes": [200]})[0], "ok")
        self.assertEqual(c("duckduckgo", {"rows": [], "status_codes": [403], "body": "x"}), ("backend_failure", "HTTP 403"))
        self.assertTrue(c("duckduckgo", {"rows": [], "status_codes": [202], "body": ""})[1].startswith("rate_limited"))
        self.assertEqual(c("duckduckgo", {"rows": [], "status_codes": [200], "body": DDG_CHALLENGE})[0], "backend_failure")
        self.assertEqual(c("duckduckgo", {"rows": [], "status_codes": [200], "body": DDG_NO_RESULTS_PAGE})[0], "genuine_zero")
        self.assertEqual(c("duckduckgo", {"rows": [], "status_codes": [200], "body": DDG_CHANGED_LAYOUT})[0], "parse_failure")
        self.assertEqual(c("brave", {"rows": [], "error": "TimeoutException: timed out"})[0], "backend_failure")
        self.assertEqual(c("brave", {"rows": [], "error": "DDGSException: No results found.", "status_codes": None})[0],
                         "unclassified_zero")
        outs = lambda *o: iv.search_outcome([{"outcome": x, "hits": 0} for x in o])  # noqa: E731
        self.assertEqual(outs("genuine_zero", "genuine_zero"), "genuine_zero")
        self.assertEqual(outs("genuine_zero", "backend_failure"), "backend_failure")
        self.assertEqual(outs("backend_failure", "parse_failure"), "parse_failure")

    def test_configuration_errors_fail_at_construction(self):
        reg = {"duckduckgo": object, "brave": object, "bing": type("Bing", (), {"disabled": True})}
        with self.assertRaises(iv.SearchConfigurationError):
            iv.check_engines(["duckduckgo", "bing"], reg)            # disabled -> ddgs would silently run 'auto'
        with self.assertRaises(iv.SearchConfigurationError):
            iv.check_engines(["duckduckgo", "wikipedia"], {**reg, "wikipedia": object})
        with self.assertRaises(iv.SearchConfigurationError):
            iv.check_engines(["nosuch"], reg)
        with self.assertRaises(iv.SearchConfigurationError):
            iv.IntegratedSearch(lambda: None, region="wt-wt")
        self.assertEqual(iv.check_engines(["duckduckgo", "brave"], reg), ["duckduckgo", "brave"])

    @unittest.skipUnless(HAVE_DDGS, "ddgs not installed")
    def test_installed_ddgs_registry_accepts_defaults_and_v1_list_had_a_disabled_engine(self):
        self.assertEqual(iv.check_engines(iv.SEARCH_BACKENDS, _DDGS_ENGINES["text"]), list(iv.SEARCH_BACKENDS))
        if "bing" not in _DDGS_ENGINES["text"]:
            with self.assertRaises(iv.SearchConfigurationError):     # the V1 default list
                iv.check_engines(("duckduckgo", "bing", "brave", "mojeek", "yahoo"), _DDGS_ENGINES["text"])

    @unittest.skipUnless(HAVE_DDGS, "ddgs not installed")
    def test_ddgs_facade_hides_http_failures_engine_classes_expose_them(self):
        """The REAL ddgs code with a fake HTTP layer (no network). Through the ``DDGS.text`` facade (V1's path) an
        HTTP 403, a rate-limit 202, a bot page and an unparseable page all surface as 'No results found.'; through the
        engine classes (1.1) they are told apart."""
        from ddgs import DDGS
        cases = {"403": (403, "denied"), "202": (202, ""), "challenge": (200, DDG_CHALLENGE),
                 "changed_layout": (200, DDG_CHANGED_LAYOUT), "no_results": (200, DDG_NO_RESULTS_PAGE), "ok": (200, DDG_RESULT_PAGE)}
        facade, engine = {}, {}
        for name, (status, text) in cases.items():
            with mock.patch.object(_ddgs_http.HttpClient, "request", _http(status, text)):
                s1 = iv.IntegratedSearch(lambda: DDGS(timeout=5), backends=["duckduckgo"])
                s1("q", 5)
                facade[name] = s1.calls[-1]["engines"][0]["outcome"]
                s2 = iv.IntegratedSearch(backends=["duckduckgo"])
                try:
                    s2("q", 5)
                except iv.SearchRateLimited:      # the only engine is rate-limited: benched, run stops searching
                    self.assertEqual(name, "202")
                e = s2.calls[-1]["engines"][0]
                engine[name] = (e["outcome"], e["status_codes"])
        self.assertEqual({k: v for k, v in facade.items() if k != "ok"},
                         {k: "unclassified_zero" for k in cases if k != "ok"})
        self.assertEqual(facade["ok"], "ok")
        self.assertEqual(engine["403"], ("backend_failure", [403]))
        self.assertEqual(engine["202"][0], "backend_failure")
        self.assertEqual(engine["challenge"][0], "backend_failure")
        self.assertEqual(engine["changed_layout"][0], "parse_failure")
        self.assertEqual(engine["no_results"][0], "genuine_zero")
        self.assertEqual(engine["ok"], ("ok", [200]))

    def test_search_outcomes_reach_the_result_and_the_stop_reason(self):
        def transport(backend, q, region, limit):
            return {"rows": [], "error": None, "status_codes": [200], "body": DDG_NO_RESULTS_PAGE if backend == "duckduckgo" else "<p>no results found</p>"}
        reg = {b: object for b in ("duckduckgo", "brave")}
        srch = iv.IntegratedSearch(backends=["duckduckgo", "brave"], transport=transport, registry=reg)
        out, _s, _f = run(QCLAIM, pages_quake(), None, search=srch, input_url=OFFICIAL)
        self.assertEqual(out["search"]["transport"], "injected")
        self.assertTrue(all(q["outcome"] == "genuine_zero" for q in out["search"]["queries"]))
        self.assertTrue(out["acquisition"]["search_all_empty"])


LONG_FILL = " ".join(f"Paragraph filler sentence number {i} describes routine station maintenance." for i in range(12))


class EvidenceReadingTests(NoNetworkTestCase):
    def test_pdf_hard_wrap_is_not_a_sentence_boundary(self):
        body = ("Regional fact sheet\n\nNorthland is the most seismically active province, recording a magnitude 6 "
                "tremor almost every\nseason and a magnitude 7 or greater tremor every 9 years (on average). "
                "Other sentence follows here.\n\n" + LONG_FILL)
        start = body.index("season and")
        end = body.index("(on average).") + len("(on average).")
        ns, ne = iv.complete_sentences(body, start, end)
        self.assertTrue(body[ns:ne].startswith("Northland is the most seismically active province"))
        self.assertTrue(body[ns:ne].endswith("(on average)."))

    def test_abbreviations_do_not_split_and_end_is_completed(self):
        body = "Intro line.\n\nThe U.S. Bureau of Labor Statistics said payrolls rose by 12,000 in May. Next sentence here."
        start = body.index("Bureau")
        ns, ne = iv.complete_sentences(body, start, body.index("rose") + 4)
        self.assertEqual(body[ns:ne], "The U.S. Bureau of Labor Statistics said payrolls rose by 12,000 in May.")

    def test_relevant_neighbour_sentence_added(self):
        body = ("Intro.\n\nThe agency counted 4,200 claims in March. This was the highest monthly figure on record. "
                "The weather was mild.\n\n" + LONG_FILL)
        claim = "The agency counted 4,200 claims in March, the highest on record."
        s0 = body.index("This was")
        ns, ne, steps = iv.widen(claim, body, s0, body.index("on record.") + len("on record."))
        self.assertTrue(body[ns:ne].startswith("The agency counted 4,200 claims in March."))
        self.assertNotIn("weather", body[ns:ne])
        self.assertIn("neighbor", [x["kind"] for x in steps])

    def test_short_document_read_whole_within_budget(self):
        body = ("Northland seismic summary.\n\n" + " ".join(
            f"Station {i} in Northland recorded {i + 3} small tremors during the survey period." for i in range(110)))
        self.assertGreater(len(body), adaptive_reading_PRODUCT_short())
        self.assertLess(len(body), iv.judge_evidence.EVIDENCE_CHAR_LIMIT)
        page = acquire_url._page("https://n.example/s.pdf", "https://n.example/s.pdf", "t", 200, body, False, "ok", None, title="S")
        page["source_id"] = "src_short"
        rd = iv.read("Station 7 in Northland recorded 10 small tremors.", [page], {"claim": "x"}, er._policy())
        self.assertEqual(rd["whole_documents"], ["src_short"])
        self.assertEqual(len(rd["spans"]), 1)
        sp = rd["spans"][0]
        self.assertEqual(body[sp["start"]:sp["end"]], sp["quote"])
        self.assertTrue(evidence_ids.ID_PATTERN.match(sp["evidence_id"]))

    def test_long_document_pieces_are_whole_sentences_and_exact(self):
        body = ("Northland annual report\n\n" + "\n".join(
            f"In 2025 district {i} of Northland reported {100 + i} new wells and {i % 7} dry wells, according to the\n"
            f"survey office, which revised the series in March." for i in range(160)))
        self.assertGreater(len(body), iv.judge_evidence.EVIDENCE_CHAR_LIMIT)
        page = acquire_url._page("https://n.example/r", "https://n.example/r", "t", 200, body, False, "ok", None, title="R")
        page["source_id"] = "src_long"
        rd = iv.read("In 2025 district 42 of Northland reported 142 new wells.", [page], {"claim": "x"}, er._policy())
        self.assertTrue(rd["spans"])
        self.assertLessEqual(sum(len(x["quote"]) for x in rd["passages"]), iv.judge_evidence.EVIDENCE_CHAR_LIMIT)
        for sp in rd["spans"]:
            self.assertEqual(body[sp["start"]:sp["end"]], sp["quote"])
            self.assertTrue(iv._starts_sentence(body, sp["start"]), sp["quote"][:60])
            self.assertTrue(iv._ends_sentence(body, sp["end"]), sp["quote"][-60:])


def adaptive_reading_PRODUCT_short():
    import adaptive_reading
    return adaptive_reading.PRODUCT["short_page_chars"]


class SufficiencyTests(NoNetworkTestCase):
    def _rows(self, specs, plan):
        pages, sources = {}, []
        for sid, url, body, inp in specs:
            pages[sid] = {"source_id": sid, "final_url": url, "body": body, "provenance": "input_document" if inp else "x"}
            sources.append(iv._source_row(pages[sid], er._policy()))
        return iv.classify_sources({"sources": sources, "pages": pages}, plan, {sid: b for sid, _u, b, _i in specs})

    def test_authenticated_official_input_document_is_sufficient_but_not_independent(self):
        plan = {"primary": {"speaker": "U.S. Bureau of Labor Statistics", "speaker_basis": "claim_text"},
                "input_source": {"publisher": "U.S. Bureau of Labor Statistics"}}
        rows = self._rows([("i", "https://www.bls.gov/news.release/x.htm", "Payrolls rose by 12,000.", True)], plan)
        self.assertEqual(rows[0]["class"], "input_document_from_speaker_or_publisher")
        f = iv.sufficiency(rows, {"i"}, proposition="fact", unit={"consistency": "exact"})
        self.assertTrue(f["sufficient"], f)
        self.assertEqual(f["independent_group_count"], 0)
        self.assertIn("not counted as independent", f["basis"])
        self.assertTrue(iv.sufficiency(rows, {"i"}, proposition="attribution")["sufficient"])

    def test_non_official_primary_record_covers_what_it_says_not_the_facts(self):
        plan = {"primary": {"speaker": "Northland Water Association", "speaker_basis": "claim_text"},
                "input_source": {"publisher": "Northland Water Association"}}
        rows = self._rows([("i", "https://www.nwa.example/news", "NWA membership doubled.", True)], plan)
        self.assertIn(rows[0]["class"], iv.ORIGINAL_CLASSES)
        self.assertTrue(iv.sufficiency(rows, {"i"}, proposition="attribution")["sufficient"])
        self.assertFalse(iv.sufficiency(rows, {"i"}, proposition="fact")["sufficient"])

    def test_unknown_input_document_is_never_its_own_confirmation(self):
        rows = self._rows([("i", "https://blog.example.org/post", "Claim text.", True)], None)
        f = iv.sufficiency(rows, {"i"}, proposition="fact")
        self.assertFalse(f["sufficient"])
        self.assertEqual(f["independent_group_count"], 0)

    def test_relevance_is_separate_from_authority(self):
        rows = self._rows([("o", "https://www.usgs.gov/x", "Rates for a different period.", False)], None)
        f = iv.sufficiency(rows, {"o"}, proposition="fact", unit={"consistency": "scope_differs"})
        self.assertFalse(f["sufficient"])
        self.assertFalse(f["relevant"])
        self.assertTrue(f["authority_sources"])


class OutcomeTests(NoNetworkTestCase):
    def test_no_evidence_acquired_names_search_and_fetch_causes(self):
        def transport(backend, q, region, limit):
            return {"rows": [], "error": None, "status_codes": [403], "body": "denied"}
        srch = iv.IntegratedSearch(backends=["duckduckgo"], transport=transport, registry={"duckduckgo": object})
        out, _s, _f = run(QCLAIM, {}, Scripted(approx_supported), search=srch, input_url="https://input.example/a")
        o = out["outcome"]
        self.assertEqual(o["status"], "no_evidence_acquired")
        self.assertTrue(any(c.startswith("search: backend_failure") for c in o["causes"]), o["causes"])
        self.assertTrue(any("fetch https://input.example/a" in c for c in o["causes"]), o["causes"])
        self.assertEqual(out["accounting"]["initial_judge"], 0)

    def test_execution_failure_is_not_an_insufficient_judgment(self):
        def forged(_by_url):
            return reply("supported", [unit("U1", QCLAIM, "supported", ["ev_0000000000000000"])], ["ev_0000000000000000"])
        out, _s, _f = run(QCLAIM, pages_quake(), Scripted(forged), max_rounds=0)
        self.assertEqual(out["outcome"]["status"], "execution_failure")

    def test_completed_insufficient_evidence_is_a_finished_judgment(self):
        def r(by_url):
            e = by_url[NEWS][0]
            return reply("insufficient_evidence", [unit("U1", "Quakeland has a magnitude 8 earthquake every 14 years on average",
                                                        "unverified", [], kind="number", consistency="not_addressed",
                                                        material_difference=False)], [e])
        out, _s, _f = run(QCLAIM, pages_quake(), Scripted(r), max_rounds=0)
        self.assertEqual((out["outcome"]["status"], out["label"]), ("completed", "insufficient_evidence"))
        cov = out["verification"]["adjudication"]["coverage"]
        self.assertEqual(cov["in_decisive_units"], [])                 # mentioned in an unverified unit is not 'covered'
        self.assertIn("N:14", cov["mentioned"])

    def test_clarification_required_outcome(self):
        def r(by_url):
            e = by_url[QPAGE][0]
            return reply("supported", [unit("U1", "The quoted words appear in a record of the statement", "supported", [e],
                                            kind="quotation", consistency="exact", material_difference=False)], [e])
        out, _s, _f = run(QUOTE_CLAIM, quote_pages(), Scripted(r), plan=quote_plan(), max_rounds=0)
        self.assertEqual(out["outcome"]["status"], "clarification_required")
        self.assertTrue(out["outcome"]["clarification_required"])

    def test_open_plan_quality_issue_is_a_diagnostic(self):
        plan = {"original_claim": QCLAIM, "primary": {"object_type": "world_fact"}, "questions": [], "implicit_relations": [],
                "unresolved_issues": [{"code": "scope_ambiguous", "material": True, "detail": {"note": "x"}}]}
        out, _s, _f = run(QCLAIM, pages_quake(), Scripted(approx_supported), plan=plan, max_rounds=0)
        adj = out["verification"]["adjudication"]
        self.assertEqual(out["label"], "supported", adj["reasons"])
        self.assertEqual(adj["diagnostics"]["open_plan_issues"], ["scope_ambiguous"])

    def test_one_authoritative_state(self):
        out, _s, _f = run(QCLAIM, pages_quake(), Scripted(approx_supported), max_rounds=0)
        v = out["verification"]
        self.assertEqual(v["original_claim"], QCLAIM)
        self.assertEqual(v["label"], out["label"])
        self.assertEqual(v["outcome"], out["outcome"])
        for k in ("units", "sources", "unit_sufficiency", "questions", "components", "adjudication"):
            self.assertIn(k, v)
        for gone in ("adjudication", "state", "ledger", "provenance"):
            self.assertNotIn(gone, out)




# =============================================================================================== 7. frozen artifacts
SNAP = Path(os.path.expanduser(os.environ.get("T211U_SNAPSHOT", "~/.factthread_local/alpha/evidence_retrieval/t210u/live_snapshot")))
PLANS = Path(os.path.expanduser("~/.factthread_local/alpha/claim_intelligence/t197u/GUARDED_t197u.json"))


def _frozen(cid):
    d = SNAP / f"B_{cid}"
    r = json.loads((d / "RESULT.json").read_text())
    pages = {}
    for f in glob.glob(str(d / "page_cache" / "pages" / "*.json")):
        p = json.loads(Path(f).read_text())
        pages[p["source_id"]] = p
    return r, pages


def _readjudicate(cid):
    """Recorded B-arm replies re-adjudicated with the integrated deterministic rules (no model, no network)."""
    r, pages = _frozen(cid)
    res = r["result"]
    plan = json.loads(PLANS.read_text())[cid]
    sha = iv._canon(plan)
    st, led = iv.VerificationState(r["claim"], plan), iv.EvidenceLedger()
    ev = {e["evidence_id"]: e for e in res["evidence"]}
    seq = [(res["initial"]["semantic"], [ev[e] for e in dict.fromkeys(res["initial"]["semantic"].get("cited_evidence_ids") or []) if e in ev])]
    if (res.get("investigation") or {}).get("rounds"):
        seq.append((res["semantic"], res["evidence"]))
    srcs = {s["source_id"]: s for s in res["sources"]}
    adj = None
    for i, (sem_f, spans) in enumerate(seq, 1):
        sem = iv.recorded_semantic(sem_f)
        if sem["units"].get("status") == "valid":
            led.merge(sem["units"]["units"], spans, i)
        used = {s["source_id"] for s in spans} | {s["source_id"] for s in led.spans.values()}
        rd = {"spans": spans, "sources": [srcs[x] for x in srcs if x in used], "pages": pages}
        prov = iv.assess(r["claim"], plan, rd, led)
        st.update(led, prov["unit_sufficiency"], i)
        adj = iv.adjudicate(r["claim"], plan, st, led, sem, prov)
        qr = iv.quotation_readings(r["claim"], plan, rd, led, prov)
    assert iv._canon(plan) == sha
    return adj, prov, led, qr


@private("~/.factthread_local/alpha/evidence_retrieval/t210u/live_snapshot", "~/.factthread_local/alpha/claim_intelligence/t197u")
class FrozenArtifactTests(NoNetworkTestCase):
    def test_C_e1_original_source_establishes_attribution(self):
        adj, prov, _l, _q = _readjudicate("C_e1")
        self.assertEqual(adj["label"], "supported", adj["reasons"])
        self.assertTrue(all(r["class"] == "speaker_own" for r in prov["sources"] if r["reg_host"] == "bls.gov"))

    def test_B_b9_recorded_refuted_without_materiality_is_withheld(self):
        adj, _p, _l, _q = _readjudicate("B_b9")
        self.assertEqual(adj["latest_judge_verdict"], "refuted")
        self.assertEqual(adj["label"], "insufficient_evidence")
        self.assertTrue(any(x.startswith("contradiction_materiality_not_assessed") for x in adj["reasons"]))

    def test_B_b9_alaska_header_kept(self):
        _r, pages = _frozen("B_b9")
        body = next(p["body"] for p in pages.values() if "earthquake-risk" in (p.get("final_url") or ""))
        self.assertEqual(iv.expand_context(body, 4471, 4961), (4422, ["Since 1900, Alaska has had an average of:"]))

    def test_u3_clarification_quote_found_evidence_kept(self):
        adj, prov, led, qr = _readjudicate("u3_pfas_hhs_quote")
        self.assertEqual(adj["label"], "insufficient_evidence")
        self.assertTrue(adj["clarification_required"])
        self.assertEqual(qr["quotation_authenticity"]["status"], "verbatim_in_evidence")
        self.assertTrue(any(r["class"] == "republication" and r["republishes_original"] for r in prov["sources"]))
        self.assertIn("ev_bb6b2d946238dc67", led.units["U1"]["evidence_ids"])   # round-1 edge kept after round 2


# ---- t212u live artifacts (read-only), re-adjudicated / re-read with the 1.1 deterministic rules. The recorded
# replies were produced under the V1 prompt and packet; this checks the deterministic layer only, not a new model run.
T212 = Path(os.path.expanduser(os.environ.get("T216U_T212U_LIVE", "~/.factthread_local/alpha/evidence_retrieval/t212u/live")))


def _t212_pages():
    pages = {}
    for f in glob.glob(str(T212 / "A_C_e1" / "page_cache" / "pages" / "*.json")):
        p = json.loads(Path(f).read_text())
        pages[p["source_id"]] = p
    return pages


def _t212_readjudicate(cid):
    r = json.loads((T212 / f"I_{cid}" / "RESULT.json").read_text())
    res = r["result"]
    plan = json.loads(PLANS.read_text())[cid]
    st = iv.VerificationState(r["claim"], plan)
    spans = res["evidence"]
    pages, srcs = {}, []
    for row in res["provenance"]["sources"]:
        pg = {"source_id": row["source_id"], "final_url": row["url"], "body": "",
              "provenance": "input_document" if row["is_input"] else "round1"}
        pages[row["source_id"]] = pg
        srcs.append(iv._source_row(pg, er._policy()))
    sem = res["semantic"]
    if sem.get("status") == "judged" and (sem.get("units") or {}).get("status") == "valid":
        st.ledger.merge(sem["units"]["units"], spans, 1)
    rd = {"spans": spans, "sources": srcs, "pages": pages, "pages_read": len(pages)}
    prov = iv.assess(r["claim"], plan, rd, st.ledger) if srcs else {"sources": [], "unit_sufficiency": {}}
    st.update(st.ledger, prov["unit_sufficiency"], 1)
    adj = iv.adjudicate(r["claim"], plan, st, st.ledger, sem, prov)
    st.record(prov, adj)
    corpus = [{"url": f["url"], "fetch_status": f["status"], "error": f.get("error"), "body": "x" * (f.get("chars") or 0),
               "provenance": "input_document" if i == 0 else "round1"} for i, f in enumerate(r["trace"]["fetch"])]
    calls = [{"query": s["query"], "outcome": "unclassified_zero", "hits": 0, "engines": []} for s in r["trace"]["search"]]
    acq = iv.acquisition(types.SimpleNamespace(calls=calls, transport_kind="ddgs_facade(V1, recorded)", attempts=None), corpus, rd)
    st.outcome = iv.decide_outcome(sem, rd, adj, acq)
    return r, adj, prov, st


@private("~/.factthread_local/alpha/evidence_retrieval/t212u/live", "~/.factthread_local/alpha/claim_intelligence/t197u")
class FrozenT212uTests(NoNetworkTestCase):
    def test_recorded_I_arm_search_had_no_per_engine_status(self):
        for cid in ("C_e1", "B_b9", "u3_pfas_hhs_quote"):
            r = json.loads((T212 / f"I_{cid}" / "RESULT.json").read_text())
            self.assertTrue(all(s["error"] == "integrated search found nothing (no engine returned results)" for s in r["trace"]["search"]))
            hosts = [b["target"] for b in r["trace"]["backend"]]
            self.assertEqual(len(hosts), 3 * len(r["trace"]["search"]))
            self.assertEqual(set(hosts), {"html.duckduckgo.com", "search.brave.com", "www.mojeek.com"})

    def test_C_e1_official_input_document_sufficient_not_independent(self):
        _r, adj, prov, st = _t212_readjudicate("C_e1")
        self.assertEqual(adj["label"], "supported", adj["reasons"])
        for uid in ("U1", "U2"):
            su = prov["unit_sufficiency"][uid]
            self.assertTrue(su["sufficient"], su)
            self.assertEqual(su["independent_group_count"], 0)
            self.assertIn("not counted as independent", su["basis"])
        self.assertEqual(st.outcome["status"], "completed")

    def test_B_b9_unverified_units_are_not_reported_as_covered(self):
        _r, adj, _p, st = _t212_readjudicate("B_b9")
        self.assertEqual(adj["label"], "insufficient_evidence")
        self.assertEqual(adj["coverage"]["in_decisive_units"], [])
        self.assertEqual(st.outcome["status"], "completed")

    def test_u3_no_evidence_and_clarification_are_separate(self):
        _r, adj, _p, st = _t212_readjudicate("u3_pfas_hhs_quote")
        self.assertEqual(st.outcome["status"], "no_evidence_acquired")
        self.assertTrue(st.outcome["clarification_required"])
        self.assertTrue(any("HTTP 403" in c for c in st.outcome["causes"]), st.outcome["causes"])

    def test_C_e1_input_page_reread_whole_sentences_exact_ids(self):
        r = json.loads((T212 / "I_C_e1" / "RESULT.json").read_text())
        sha = r["trace"]["fetch"][0]["content_sha256"]
        page = next(p for p in _t212_pages().values() if p.get("content_sha256") == sha)
        page = {**page, "provenance": "input_document"}
        rd = iv.read(r["claim"], [page], {"claim": r["claim"]}, er._policy())
        self.assertTrue(rd["spans"])
        self.assertLessEqual(sum(len(x["quote"]) for x in rd["passages"]), iv.judge_evidence.EVIDENCE_CHAR_LIMIT)
        body = page["body"]
        for sp in rd["spans"]:
            self.assertEqual(body[sp["start"]:sp["end"]], sp["quote"])
            self.assertTrue(evidence_ids.ID_PATTERN.match(sp["evidence_id"]))
            self.assertTrue(iv._starts_sentence(body, sp["start"]) or body[sp["start"]].isupper(), sp["quote"][:80])



if __name__ == "__main__":
    unittest.main()
