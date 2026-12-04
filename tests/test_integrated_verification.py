"""Integrated Verification V1 (FACTTHREAD_INTEGRATED_VERIFICATION, default off).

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
    return {e: srcs.get(s) for e, s in re.findall(r'"evidence_id": "(ev_[0-9a-f]+)", "source_id": "(src_[0-9a-f]+)"', user)}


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
        for f in [*(ROOT / "pipeline").glob("*.py"), *(ROOT / "web").glob("*.py"), *(ROOT / "scripts").glob("*.py")]:
            if f.name == "integrated_verification.py":
                continue
            self.assertNotRegex(f.read_text(encoding="utf-8"), r"\bintegrated_verification\b", f.name)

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

    def test_wt_region_rejected_and_rate_limit_stops(self):
        with self.assertRaises(ValueError):
            iv.IntegratedSearch(lambda: None, region="wt-wt")

        class Limited:
            def text(self, *a, **k):
                raise RuntimeError("202 Ratelimit")

        s = iv.IntegratedSearch(lambda: Limited())
        with self.assertRaises(iv.SearchRateLimited):
            s("q", 5)
        self.assertEqual(s.attempts, 1)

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
        self.assertEqual(out["label"], "supported", out["adjudication"]["reasons"])
        self.assertTrue(out["adjudication"]["diagnostics"]["approximation"])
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
        self.assertTrue(any(x.startswith("contradiction_materiality_not_assessed") for x in out["adjudication"]["reasons"]))

    def test_refuted_marked_approximate_is_not_material(self):
        def r(by_url):
            e = by_url[OFFICIAL][0]
            return reply("refuted", [unit("U1", "Quakeland has a magnitude 8 earthquake every 14 years on average", "contradicted", [e],
                                          kind="number", consistency="approximate", material_difference=False)], [e])
        out, _s, _f = run(QCLAIM, pages_quake(), Scripted(r), max_rounds=0)
        self.assertEqual(out["label"], "insufficient_evidence")
        self.assertTrue(any(x.startswith("contradiction_not_material") for x in out["adjudication"]["reasons"]))

    def test_material_contradiction_needs_the_same_provenance_as_support(self):
        def from_news(by_url):
            e = by_url[NEWS][0]
            return reply("refuted", [unit("U1", "Quakeland has a magnitude 8 earthquake every 14 years on average", "contradicted", [e],
                                          kind="number", consistency="discrepant", material_difference=True)], [e])
        out, _s, _f = run(QCLAIM, pages_quake(), Scripted(from_news), max_rounds=0)
        self.assertEqual(out["label"], "insufficient_evidence")
        self.assertTrue(any(x.startswith("evidence_not_sufficient_for_contradiction") for x in out["adjudication"]["reasons"]))

        def from_official(by_url):
            e = by_url[OFFICIAL][0]
            return reply("refuted", [unit("U1", "Quakeland has a magnitude 8 earthquake every 14 years on average", "contradicted", [e],
                                          kind="number", consistency="discrepant", material_difference=True)], [e])
        out, _s, _f = run(QCLAIM, pages_quake(), Scripted(from_official), max_rounds=0)
        self.assertEqual(out["label"], "refuted", out["adjudication"]["reasons"])

    def test_units_must_cover_every_claim_component(self):
        def partial(by_url):
            e = by_url[OFFICIAL][0]
            return reply("supported", [unit("U1", "Quakeland has a magnitude 8 earthquake", "supported", [e],
                                            kind="fact", consistency="exact", material_difference=False)], [e])
        out, _s, _f = run(QCLAIM, pages_quake(), Scripted(partial), max_rounds=0)
        self.assertEqual(out["label"], "insufficient_evidence")
        self.assertIn("N:14", out["adjudication"]["coverage"]["missing_blocking"])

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
        self.assertTrue(out["adjudication"]["clarification_required"])
        qr = out["quotation_readings"]
        self.assertEqual(qr["quotation_authenticity"]["status"], "verbatim_in_evidence")
        self.assertIn("Secretary Jane Q. Public", qr["attribution"]["speaker_cues_in_evidence"][0])
        self.assertTrue(qr["clarification"]["required"])
        intent = [q for q in out["state"]["questions"] if q["kind"] == "intent"][0]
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
        q1 = [q for q in out["state"]["questions"] if q["id"] == "Q1"][0]
        self.assertEqual(q1["status"], "resolved_by_evidence")
        rel = [q for q in out["state"]["questions"] if q["origin"] == "implicit_relation"][0]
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


if __name__ == "__main__":
    unittest.main()
