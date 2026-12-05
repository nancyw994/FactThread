"""Integrated Verification 1.1.1 CANDIDATE (pipeline/integrated_verification_candidate.py; t245u).

* The whole frozen 1.1 behaviour suite (tests/test_integrated_verification.py) is re-run against the candidate module,
  except the two checks that are version-specific (module naming, prompt version string; the candidate's judge prompt is
  byte-identical to 1.1 instead, checked here).
* General regression tests for the candidate fixes (schema compatibility, authority hints, proposition types, input
  document rule, copies of official sources, source priority within the same budget, entity-keeping follow-up queries).
  No claim-specific exception: every test uses synthetic fixtures.
* @private: post-hoc replay of the saved t240u real_run2 records (scripts/replay_candidate.py). The 1.1 replay must
  reproduce every recorded 1.1 label; the candidate must not lose a correct label. Development-set replay, not a benchmark.
All offline: synthetic pages / hits / replies, no network, no model."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "pipeline"), str(ROOT / "tests"), str(ROOT / "scripts")]

import evidence_reasoning as er  # noqa: E402
import integrated_verification as frozen  # noqa: E402
import integrated_verification_candidate as C  # noqa: E402
import test_integrated_verification as T  # noqa: E402
from network_guard import NoNetworkTestCase  # noqa: E402
from private_data import private  # noqa: E402

FIXTURES = Path.home() / ".factthread_local/alpha/evidence_retrieval/t240u/real_run2/records"
VERSION_SPECIFIC = {"test_no_shipped_module_imports_the_integrated_path", "test_prompt_delta_applied_once_and_base_prompt_untouched"}


def _frozen_suite_on_candidate():
    """Every TestCase of the 1.1 suite, re-run with its module-level ``iv`` bound to the candidate."""
    out = {}
    for name in dir(T):
        cls = getattr(T, name)
        if not (isinstance(cls, type) and issubclass(cls, unittest.TestCase)) or cls.__module__ != T.__name__:
            continue

        def setUp(self, _base=cls):
            p = mock.patch.object(T, "iv", C)
            p.start()
            self.addCleanup(p.stop)
            _base.setUp(self)
        attrs = {"setUp": setUp, "__module__": __name__}
        for skip in VERSION_SPECIFIC:
            if hasattr(cls, skip):
                attrs[skip] = unittest.skip("version-specific 1.1 check (see CandidateIdentityTests)")(lambda self: None)
        out["Candidate_" + name] = type("Candidate_" + name, (cls,), attrs)
    return out


globals().update(_frozen_suite_on_candidate())


def run_c(claim, pages, complete, **kw):
    with mock.patch.object(T, "iv", C):
        return T.run(claim, pages, complete, **kw)


class CandidateIdentityTests(NoNetworkTestCase):
    def test_frozen_reference_is_untouched_and_the_prompt_is_identical(self):
        self.assertEqual(frozen.VERSION, "integrated-verification-1.1")
        self.assertEqual(C.VERSION, "integrated-verification-1.1.1-candidate")
        self.assertEqual(C.system_prompt(), frozen.system_prompt())        # recorded 1.1 replies are valid replay input
        self.assertEqual(C.UNIT_KINDS, frozen.UNIT_KINDS)
        self.assertEqual(C.CONSISTENCY, frozen.CONSISTENCY)
        self.assertEqual((C.MAX_ROUND1_PAGES, C.MAX_NEW_PAGES_PER_ROUND, C.DEFAULT_MAX_REPAIRS),
                         (frozen.MAX_ROUND1_PAGES, frozen.MAX_NEW_PAGES_PER_ROUND, frozen.DEFAULT_MAX_REPAIRS))   # same budgets

    def test_flag_still_default_off(self):
        self.assertFalse(C.enabled({}))
        with self.assertRaises(RuntimeError):
            C.verify({"claim": "x"}, None, search=lambda q, n: ([], None), fetch=lambda u: {}, complete=None, env={})


# ------------------------------------------------------------------------------------------------ (a) schema
class SchemaCompatibilityTests(NoNetworkTestCase):
    def test_normalize_kind_maps_only_unambiguous_values(self):
        n = C.normalize_kind
        for v in C.UNIT_KINDS:
            self.assertEqual(n(v), (v, "exact"))
        for v, want in (("Time", "time"), (" number ", "number"), ("Attribution", "attribution"), ("date", "time"),
                        ("Year", "time"), ("date-time", "time"), ("quote", "quotation"), ("numeric", "number")):
            self.assertEqual(n(v), (want, "normalized"), v)
        for v in ("event", "location", "person", "date_range_and_scope", "", 5, ["time"]):
            self.assertEqual(n(v)[0], None, v)                  # unknown or ambiguous: never mapped
        self.assertEqual(n(None), (None, "absent"))

    def _spans(self):
        return [{"evidence_id": "ev_1111111111111111", "source_id": "s1", "url": "https://a.example/x", "start": 0, "end": 10,
                 "quote": "Some text."}]

    def _raw(self, **unit_fields):
        return T.reply("supported", [T.unit("U1", "A thing happened in 1999", "supported", ["ev_1111111111111111"],
                                            **unit_fields)], ["ev_1111111111111111"])

    def test_alias_kind_is_normalized_and_recorded_not_invalid(self):
        out = C.parse_units(self._raw(kind="date", consistency="exact", material_difference=False), self._spans(), "supported")
        self.assertEqual(out["status"], "valid", out)
        self.assertEqual(out["units"][0]["kind"], "time")
        self.assertEqual(out["units"][0]["kind_raw"], "date")
        self.assertEqual(out["recoverable"][0]["action"], "normalized to 'time'")
        self.assertEqual(frozen.parse_units(self._raw(kind="date", consistency="exact", material_difference=False),
                                            self._spans(), "supported")["status"], "invalid")   # 1.1 behaviour, for contrast

    def test_unknown_kind_is_recoverable_metadata(self):
        out = C.parse_units(self._raw(kind="event", consistency="exact", material_difference=False), self._spans(), "supported")
        self.assertEqual(out["status"], "valid")
        self.assertIsNone(out["units"][0]["kind"])                # not guessed
        self.assertEqual(out["units"][0]["relation"], "supported")
        self.assertIn("unknown kind cleared", out["recoverable"][0]["action"])

    def test_semantic_fields_stay_strict(self):
        bad_cons = C.parse_units(self._raw(kind="time", consistency="roughly", material_difference=False), self._spans(), "supported")
        self.assertEqual(bad_cons["status"], "invalid")
        bad_md = C.parse_units(self._raw(kind="time", consistency="exact", material_difference="no"), self._spans(), "supported")
        self.assertEqual(bad_md["status"], "invalid")

    def test_evidence_authenticity_is_unchanged(self):
        forged = T.reply("supported", [T.unit("U1", "x", "supported", ["ev_9999999999999999"], kind="date")], ["ev_9999999999999999"])
        self.assertNotEqual(C.parse_units(forged, self._spans(), "supported")["status"], "valid")

    def test_end_to_end_a_date_kind_no_longer_discards_a_valid_judgment(self):
        def r(by_url):
            e = by_url[T.OFFICIAL][0]
            return T.reply("supported", [T.unit("U1", T.QCLAIM, "supported", [e], kind="date", consistency="approximate",
                                                material_difference=False, note="13 vs 14 on average")], [e])
        out_c, _s, _f = run_c(T.QCLAIM, T.pages_quake(), T.Scripted(r, r))
        out_f, _s, _f = T.run(T.QCLAIM, T.pages_quake(), T.Scripted(r, r))
        self.assertEqual(out_f["label"], "insufficient_evidence")                       # 1.1: invalid enum
        self.assertEqual(out_c["label"], "supported", out_c["verification"]["adjudication"]["reasons"])
        self.assertEqual(out_c["semantic"]["units"]["recoverable"][0]["field"], "kind")


# ------------------------------------------------------------------------------------------------ (b) evidence
P = er._policy()


class AuthorityHintTests(NoNetworkTestCase):
    def test_government_intergovernmental_and_agency_hosts_are_official(self):
        for u in ("https://www.usgs.gov/x", "https://www.who.int/x", "https://www.gov.uk/x", "https://www.mhlw.go.jp/x",
                  "https://www.canada.ca.gc.ca/x", "https://ec.europa.eu/x", "https://global.jaxa.jp/press/x",
                  "https://www.esa.int/x", "https://www.ipcc.ch/report/x"):
            self.assertTrue(C.authority_hint(u, P)["official"], u)

    def test_hosted_articles_publishers_and_others_are_not_official_by_host(self):
        for u in ("https://pmc.ncbi.nlm.nih.gov/articles/PMC1/", "https://europepmc.org/article/x", "https://www.nature.com/a",
                  "https://en.wikipedia.org/wiki/X", "https://www.theguardian.com/x", "https://satnews.com/x",
                  "https://govtech.com/x", "https://www.go.com/x"):
            self.assertFalse(C.authority_hint(u, P)["official"], u)

    def test_hint_feeds_the_source_row(self):
        row = C._source_row({"source_id": "s", "url": "https://global.jaxa.jp/press/1", "provenance": "round1"}, P)
        self.assertEqual((row["tier"], row["official"]), (1, True))


def rows_for(sources, spans_text, claim, plan=None):
    rd = {"sources": [C._source_row({"source_id": sid, "url": url, "provenance": "input_document" if inp else "round1"}, P)
                      for sid, url, inp in sources],
          "pages": {sid: {"body": "", "title": ""} for sid, _u, _i in sources}}
    return C.classify_sources(rd, plan, spans_text, claim)


class PropositionAndSufficiencyTests(NoNetworkTestCase):
    def test_three_proposition_types(self):
        self.assertEqual(C.proposition_type({"kind": "quotation", "text": "x"}, None), "attribution")
        self.assertEqual(C.proposition_type({"kind": "fact", "text": "The 2023 survey report states that 40% of adults agree"}, None),
                         "document_content")
        self.assertEqual(C.proposition_type({"kind": "number", "text": "Oceans hold 96.5% of Earth's water"}, None), "fact")

    def test_named_organisation_own_host_is_primary_for_document_content(self):
        claim = "The ABCD annual report states that 40% of members voted."
        rows = rows_for([("s1", "https://www.abcd.org/report", False)], {"s1": "40% of members voted"}, claim)
        self.assertEqual(rows[0]["class"], "named_org_own")
        su = C.sufficiency(rows, {"s1"}, proposition="document_content")
        self.assertTrue(su["sufficient"], su)

    def test_input_document_never_corroborates_itself(self):
        claim = "A local bakery sold 5,000 loaves in May."
        rows = rows_for([("in", "https://news.example.com/story", True)], {"in": "sold 5,000 loaves"}, claim)
        su = C.sufficiency(rows, {"in"}, proposition="fact")
        self.assertFalse(su["sufficient"])
        self.assertEqual(su["independent_group_count"], 0)

    def test_an_official_primary_input_document_may_establish_a_fact_within_its_authority(self):
        claim = "USGS estimates that oceans hold about 96.5% of Earth's water."
        rows = rows_for([("in", "https://www.usgs.gov/water", True)], {"in": "about 96.5 percent"}, claim)
        su = C.sufficiency(rows, {"in"}, proposition="fact")
        self.assertTrue(su["sufficient"], su)
        self.assertEqual(su["independent_group_count"], 0)          # still never counted as independent

    def test_requirements_are_not_lowered_for_secondary_sources(self):
        claim = "The bridge took six hours to open."
        one = rows_for([("a", "https://blog.example.com/x", False)], {"a": "six hours"}, claim)
        self.assertFalse(C.sufficiency(one, {"a"}, proposition="fact")["sufficient"])
        nat = rows_for([("n", "https://www.nature.com/articles/x", False)], {"n": "six hours"}, claim)
        self.assertFalse(C.sufficiency(nat, {"n"}, proposition="fact")["sufficient"])   # a journal host is not 'official'

    def test_a_verbatim_copy_of_an_official_source_is_one_group_without_authority(self):
        sent = "The agency confirmed that the lander touched down on the lunar surface at twenty past midnight local time today."
        rows = rows_for([("o", "https://global.jaxa.jp/press/1", False), ("c", "https://repost.example.com/x", False)],
                        {"o": sent, "c": "Reposted. " + sent}, "The lander touched down on the moon.")
        by = {r["source_id"]: r for r in rows}
        self.assertEqual(by["c"]["copies_official_source"], "jaxa.jp")
        self.assertEqual(by["c"]["group"], by["o"]["group"])
        su = C.sufficiency(rows, {"c"}, proposition="fact")
        self.assertFalse(su["sufficient"])                            # the copy alone carries no authority


class SourceSelectionTests(NoNetworkTestCase):
    CLAIM = "The ABCD agency reported that the reservoir held 12 billion litres in 2021."

    def cands(self):
        return [{"url": "https://www.youtube.com/watch?v=1", "title": "reservoir video", "snippet": "reservoir 12 billion litres"},
                {"url": "https://blog.example.com/a", "title": "Reservoir facts", "snippet": "the reservoir held 12 billion litres"},
                {"url": "https://www.water.gov/reservoir", "title": "Reservoir storage 2021", "snippet": "held 12 billion litres in 2021"},
                {"url": "https://www.other.gov/unrelated", "title": "Budget", "snippet": "annual budget tables"}]

    def test_relevant_official_first_low_text_last_same_set(self):
        got = C.prioritize(self.cands(), self.CLAIM, P)
        self.assertEqual([c["url"] for c in got], ["https://www.water.gov/reservoir", "https://blog.example.com/a",
                                                    "https://www.other.gov/unrelated", "https://www.youtube.com/watch?v=1"])
        self.assertEqual(sorted(c["url"] for c in got), sorted(c["url"] for c in self.cands()))   # nothing added or dropped

    def test_named_org_own_host_counts_as_primary(self):
        got = C.prioritize([{"url": "https://x.example.com/a", "title": "reservoir 12 billion litres 2021"},
                            {"url": "https://abcd.org/news", "title": "Reservoir held 12 billion litres in 2021"}], self.CLAIM, P)
        self.assertEqual(got[0]["url"], "https://abcd.org/news")

    def test_round1_still_opens_the_same_number_of_pages(self):
        def search(q, limit):
            hits = [{"title": t, "url": u, "quote": next(x for x in b.split("\n") if "every" in x and "13" in x)}
                    for u, (t, b) in T.pages_quake().items()]
            return list(reversed(hits))[:limit], None                 # raw rank: the news page first
        out, _s, fetch = run_c(T.QCLAIM, T.pages_quake(), T.Scripted(T.approx_supported, T.approx_supported), search=search)
        self.assertLessEqual(len(out["round1"]["selected"]), C.MAX_ROUND1_PAGES)
        self.assertEqual(out["round1"]["selected"][0], T.OFFICIAL)    # official + relevant moved ahead of raw rank

    def test_follow_up_queries_keep_the_claims_entities(self):
        claim = "The first transplant at Massachusetts General Hospital took six hours in March 2024."
        self.assertEqual(C.claim_entities(claim), ["Massachusetts General Hospital"])
        q = C.gap_queries([{"type": "original_source_needed", "text": "The surgery took six hours.", "seek": None}], claim, [], {})
        self.assertIn("Massachusetts General Hospital", q[0]["query"])


# ------------------------------------------------------------------------------------------------ replay (private)
@private(str(FIXTURES))
class RecordedReplayTests(NoNetworkTestCase):
    def test_replay_reproduces_1_1_and_the_candidate_loses_no_correct_label(self):
        import replay_candidate as R
        with mock.patch.dict("os.environ", {frozen.ENV: "on"}):
            rows = {}
            for f in sorted(FIXTURES.glob("I_*.json")):
                rec = json.loads(f.read_text(encoding="utf-8"))
                a, b = R.replay(frozen, rec), R.replay(C, rec)
                self.assertEqual(a["label"], rec["label"], f.name)      # the harness reproduces the recorded 1.1 label
                rows[rec["claim_id"]] = (rec["label"], b["label"], a["raw_verdict"])
        for cid, (old, new, raw) in rows.items():
            if old == raw:
                self.assertEqual(new, old, cid)                          # no regression where 1.1 published the raw judgment
        self.assertEqual(rows["p222_n01"][1], "supported")              # kind 'date' normalised; JAXA official
        self.assertEqual(rows["p222_s02"][1], "insufficient_evidence")  # schema fixed, but one independent group only
        self.assertEqual(rows["p222_n02"][1], "insufficient_evidence")  # input-only contradiction: not lowered


if __name__ == "__main__":
    unittest.main()
