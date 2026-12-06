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
import os
import re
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
VERSION_SPECIFIC = {"test_no_shipped_module_imports_the_integrated_path", "test_prompt_delta_applied_once_and_base_prompt_untouched",
                    # 1.1 asserts the model sees system_prompt() verbatim; 1.1.1 shows it with evidence aliases
                    # (see EvidenceAliasTests.test_model_sees_aliases_and_never_the_long_ids)
                    "test_approximation_supported_with_diagnostic"}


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
    def test_http_200_browser_challenge_is_not_read_as_evidence(self):
        def fetch_html(title, body):
            html = f"<html><head><title>{title}</title></head><body><p>{body}</p></body></html>"
            return C.IntegratedFetch(lambda u: {"http_status": 200, "final_url": u, "raw": html,
                                                  "raw_bytes": html.encode(), "content_type": "text/html",
                                                  "error": None, "truncated": False})("https://example.org/paper")
        challenge = fetch_html("Checking your browser - reCAPTCHA", "Please complete the browser verification challenge.")
        self.assertEqual(challenge["fetch_status"], "unreadable_document")
        self.assertEqual(challenge["body"], "")
        self.assertIn("verification challenge", challenge["error"])
        self.assertEqual(C.read("A scientific claim", [challenge], {}, {})["spans"], [])
        self.assertEqual(fetch_html(" checking YOUR browser - recaptcha ", "Please verify.")["fetch_status"], "unreadable_document")
        article = fetch_html("A study of browser verification", "This research article discusses reCAPTCHA reliability.")
        self.assertEqual(article["fetch_status"], "ok")
        self.assertIn("reCAPTCHA reliability", article["body"])
        variant = fetch_html("Security check", "Please complete a CAPTCHA to continue.")
        self.assertEqual(variant["fetch_status"], "ok")  # known gap: unobserved challenge templates are not classified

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


# ------------------------------------------------------------------------------------------------ evidence aliases
_REAL = re.compile(r"ev_[0-9a-f]{16}")


def _cite(alias_or_id, verdict="supported"):
    """A reply that cites one id for the earthquake claim (whatever string the 'model' wrote)."""
    return T.reply(verdict, [T.unit("U1", "Quakeland has a magnitude 8 earthquake every 14 years on average", verdict,
                                    [alias_or_id], kind="number", consistency="approximate", material_difference=False,
                                    note="13 vs 14 years")], [alias_or_id],
                   {"approximation": ["catalog gives every 13 years; claim says 14 on average"]})


class EvidenceAliasTests(NoNetworkTestCase):
    def _official_alias(self, user):
        return next(e for e, u in T.packet_ids(user).items() if u == T.OFFICIAL)

    def test_alias_table_is_deterministic_and_exact(self):
        spans = [{"evidence_id": "ev_27ce93aa9e91e1e4"}, {"evidence_id": "ev_1111111111111111"}]
        a = C.EvidenceAliases(spans)
        self.assertEqual(a.to_real, {"E1": "ev_27ce93aa9e91e1e4", "E2": "ev_1111111111111111"})
        self.assertEqual(C.EvidenceAliases(spans).to_real, a.to_real)                       # same packet, same table
        self.assertEqual(a.hide('x "ev_1111111111111111" y ev_2222222222222222'), 'x "E2" y E3')  # others appended
        for ok, real in (("E1", "ev_27ce93aa9e91e1e4"), (" e1 ", "ev_27ce93aa9e91e1e4"), ("e2", "ev_1111111111111111")):
            self.assertEqual(a.resolve(ok), real)
        for bad in ("E01", "E 1", "E9", "1", "ev_27ce93aa9e1e4", "ev_27ce93aa9e91e1e", "E1,E2", "", None, 1):
            self.assertEqual(a.resolve(bad), bad)                                           # never guessed or fuzzy-matched

    def test_restore_maps_only_evidence_id_fields(self):
        a = C.EvidenceAliases([{"evidence_id": "ev_1111111111111111"}])
        raw = 'Sure: {"evidence_ids": ["E1", " e1", "E7"], "note": "E1", "verification_units": [{"evidence_ids": ["E1"]}],' \
              ' "refs": [{"evidence_id": "E1"}]} done'
        out = C.EvidenceAliases.restore(a, raw)
        body = json.loads(out[out.index("{"): out.rindex("}") + 1])
        self.assertEqual(body["evidence_ids"], ["ev_1111111111111111", "ev_1111111111111111", "E7"])
        self.assertEqual(body["note"], "E1")
        self.assertEqual(body["verification_units"][0]["evidence_ids"], ["ev_1111111111111111"])
        self.assertEqual(body["refs"][0]["evidence_id"], "ev_1111111111111111")
        self.assertTrue(out.startswith("Sure: ") and out.endswith(" done"))
        self.assertEqual(a.restore("not json {"), "not json {")

    def test_scope_check_aliases_are_restored_and_quotes_validated(self):
        eid = "ev_1111111111111111"
        a = C.EvidenceAliases([{"evidence_id": eid}])
        unit = T.unit("U1", "The treatment reduced inflammation in humans.", "supported", ["E1"], kind="fact", consistency="exact", material_difference=False,
                      study_scope_checks=[{"dimension":"subject", "relation":"different", "claim_quote":"humans", "evidence_id":"E1", "evidence_quote":"mice"}])
        raw = a.restore(T.reply("supported", [unit], ["E1"]))
        spans = [{"evidence_id": eid, "source_id": "s", "quote": "The treatment reduced inflammation in mice."}]
        parsed = C.parse_units(raw, spans, "supported")
        self.assertEqual(parsed["status"], "valid")
        self.assertEqual(parsed["units"][0]["study_scope_checks"]["checks"][0]["evidence_id"], eid)
        self.assertEqual(parsed["units"][0]["study_scope_checks"]["status"], "grounded")

    def test_model_sees_aliases_and_never_the_long_ids(self):
        c = T.Scripted(T.approx_supported)
        out, _s, _f = run_c(T.QCLAIM, T.pages_quake(), c)
        self.assertEqual(out["label"], "supported", out["verification"]["adjudication"]["reasons"])
        self.assertEqual(c.calls[0]["system"], C.alias_system_prompt(C.system_prompt()))
        self.assertIn("short aliases (E1, E2, ...)", c.calls[0]["system"])
        self.assertNotIn('"ev_..."', c.calls[0]["system"])
        for call in c.calls:
            self.assertEqual(_REAL.findall(call["user"]), [], "a long evidence id leaked to the model")
            self.assertTrue(re.search(r'"evidence_id": "E1"', call["user"]))
        self.assertTrue(all(_REAL.fullmatch(e) for e in out["verification"]["established_evidence_ids"]))
        self.assertEqual(C.system_prompt(), frozen.system_prompt())          # the recorded 1.1 prompt is unchanged

    def test_smoke_case_truncated_id_is_still_rejected(self):
        # t245u smoke claim 1: the model cited ev_27ce93aa9e1e4 for ev_27ce93aa9e91e1e4. Reproduce that shape against
        # this packet: the real id with characters dropped (and the real id itself is never shown to the model).
        ok, _s, _f = run_c(T.QCLAIM, T.pages_quake(), T.Scripted(T.approx_supported))
        real = ok["verification"]["established_evidence_ids"][0]
        truncated = real[:13] + real[15:]                       # same shape as the smoke failure: 13 hex digits kept
        self.assertNotEqual(truncated, real)
        for wrong in (truncated, real[:-1], real.upper()[:-2]):
            c = T.Scripted(lambda by_url, w=wrong: _cite(w), lambda by_url, w=wrong: _cite(w), lambda by_url, w=wrong: _cite(w))
            out, _s, _f = run_c(T.QCLAIM, T.pages_quake(), c)
            self.assertEqual(out["verification"]["outcome"]["status"], "execution_failure", wrong)
            self.assertNotEqual(out["label"], "supported")

    def test_unknown_alias_is_a_validation_failure(self):
        for wrong in ("E99", "E0", "E-1", "Evidence 1"):
            c = T.Scripted(lambda by_url, w=wrong: _cite(w), lambda by_url, w=wrong: _cite(w), lambda by_url, w=wrong: _cite(w))
            out, _s, _f = run_c(T.QCLAIM, T.pages_quake(), c)
            self.assertEqual(out["verification"]["outcome"]["status"], "execution_failure", wrong)

    def test_fail_closed_records_safe_category_and_allows_later_independent_check(self):
        bad = T.Scripted(lambda by_url: _cite("E99"))
        with mock.patch.dict(os.environ, {"FACTTHREAD_ACCEPTANCE_FAIL_CLOSED": "1"}):
            with self.assertRaisesRegex(RuntimeError, "malformed citation") as raised:
                run_c(T.QCLAIM, T.pages_quake(), bad)
        self.assertNotIn("E99", str(raised.exception))
        self.assertEqual(len(bad.calls), 1)  # no automatic retry
        good = T.Scripted(T.approx_supported)
        out, _, _ = run_c(T.QCLAIM, T.pages_quake(), good)
        self.assertEqual(out["label"], "supported")

    def test_alias_with_whitespace_or_case_is_accepted_and_quotes_stay_exact(self):
        def lower(by_url):
            return _cite(" " + by_url[T.OFFICIAL][0].lower() + " ")
        c = T.Scripted(lower)
        out, _s, _f = run_c(T.QCLAIM, T.pages_quake(), c)
        self.assertEqual(out["verification"]["outcome"]["status"], "completed")
        self.assertEqual(out["label"], "supported")
        cited = out["verification"]["established_evidence_ids"]
        self.assertTrue(cited and all(_REAL.fullmatch(e) for e in cited))     # the alias resolved to the real id
        pages = T.pages_quake()
        spans = [sp for sp in out["evidence"] if sp["evidence_id"] in cited]
        self.assertEqual(len(spans), len(cited))
        for sp in spans:                                         # quotes still come from the fetched text, verbatim
            self.assertIn(sp["quote"], pages[sp["url"]][1])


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
        for u in ("https://pmc.ncbi.nlm.nih.gov/articles/PMC1/", "https://pubmed.ncbi.nlm.nih.gov/12345/", "https://europepmc.org/article/x", "https://www.nature.com/a",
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
    def test_extended_scope_dimensions_are_grounded_and_materiality_is_diagnostic(self):
        claim = "After 12 weeks the treatment reduced blood pressure in adults."
        quote = "After 12 weeks the treatment reduced blood pressure in adults."
        eid = "ev_1111111111111111"
        unit = {"text": claim, "evidence_ids": [eid], "consistency": "exact"}
        spans = [{"evidence_id": eid, "source_id": "s", "quote": quote}]
        base = {"claim_quote": "12 weeks", "evidence_id": eid, "evidence_quote": "12 weeks"}
        rows = rows_for([("s", "https://example.gov/study", False)], {"s": quote}, claim)
        for dimension in C.STUDY_SCOPE_DIMENSIONS:
            for relation in ("same", "different", "unclear"):
                check = {**base, "dimension": dimension, "relation": relation, "materiality": "non_material"}
                result = C.validate_study_scope_checks([check], unit, spans)
                self.assertEqual(result["status"], "grounded")
                self.assertEqual(result["checks"][0]["materiality"], "non_material")
                suff = C.sufficiency(rows, {"s"}, proposition="fact", unit={**unit, "study_scope_checks": result})
                self.assertEqual(suff["sufficient"], relation == "same")
        for invalid in (None, [], "important"):
            result = C.validate_study_scope_checks([{**base, "dimension": "time", "relation": "same", "materiality": invalid}], unit, spans)
            self.assertEqual(result["status"], "invalid")
        legacy = C.validate_study_scope_checks([{**base, "dimension": "time", "relation": "same"}], unit, spans)
        self.assertEqual(legacy["checks"][0]["materiality"], "unknown")

    def test_study_scope_checks_must_be_grounded_and_mismatch_blocks_decisive_result(self):
        quote = "In mice, the treatment reduced inflammation."
        claim = "In humans, the treatment reduced inflammation."
        eid = "ev_1111111111111111"
        spans = [{"evidence_id": eid, "source_id": "s", "quote": quote}]
        unit = {"text": claim, "evidence_ids": [eid], "consistency": "exact"}
        check = {"dimension": "subject", "relation": "different", "claim_quote": "humans", "evidence_id": eid, "evidence_quote": "mice"}
        grounded = C.validate_study_scope_checks([check], unit, spans)
        self.assertEqual(grounded["status"], "grounded")
        rows = rows_for([("s", "https://example.gov/study", False)], {"s": quote}, claim)
        result = C.sufficiency(rows, {"s"}, proposition="fact", unit={**unit, "study_scope_checks": grounded})
        self.assertFalse(result["sufficient"])
        for bad in ({**check, "evidence_quote": "people"}, {**check, "claim_quote": "mice"}, {**check, "evidence_id": "ev_2222222222222222"}, {**check, "evidence_id": []}, {**check, "dimension": []}, {**check, "relation": {}}):
            invalid = C.validate_study_scope_checks([bad], unit, spans)
            self.assertEqual(invalid["status"], "invalid")
            self.assertFalse(C.sufficiency(rows, {"s"}, proposition="fact", unit={**unit, "study_scope_checks": invalid})["sufficient"])

    def test_research_metadata_is_explicit_bounded_and_not_authentication(self):
        raw = '<meta name="citation_article_type" content="research-article"><meta name="citation_publication_status" content="retracted">'
        metadata = C.research_page_metadata(raw)
        self.assertEqual((metadata["type"], metadata["status"], metadata["basis"]), ("research_article", "retracted", "publisher_html_metadata"))
        hints = C.research_document_hints({"body": "", "research_metadata": metadata})
        self.assertEqual(hints["publication_status"], "retraction_notice_present")
        absent = C.research_page_metadata('<meta name="citation_title" content="Study">')
        self.assertEqual((absent["type"], absent["status"]), ("unknown", "unknown"))
        conflict = C.research_page_metadata('<meta name="dc.type" content="review article"><meta name="citation_article_type" content="research article">')
        self.assertEqual(conflict["type"], "conflicting")

    def test_same_explicit_doi_and_cited_trial_id_cannot_count_twice(self):
        claim = "The trial reported a decrease."
        sources = [("s1", "https://example-one.org/paper"), ("s2", "https://example-two.org/paper")]
        def classified(raw1, raw2, excerpts):
            rd = {"sources": [C._source_row({"source_id": sid, "url": url, "provenance": "round1"}, P) for sid, url in sources],
                  "pages": {"s1": {"research_metadata": C.research_page_metadata(raw1)},
                            "s2": {"research_metadata": C.research_page_metadata(raw2)}}}
            return C.classify_sources(rd, None, excerpts, claim)
        first = '<meta name="citation_doi" content="10.1234/Example.1">'
        mirror = '<meta name="citation_doi" content="https://doi.org/10.1234/example.1">'
        excerpts = {"s1": "The first report describes a decrease.", "s2": "The second reports a decrease."}
        same_doi = classified(first, mirror, excerpts)
        self.assertEqual(same_doi[0]["document_doi"], "10.1234/example.1")
        result = C.sufficiency(same_doi, {"s1", "s2"}, proposition="fact")
        self.assertEqual(result["independent_group_count"], 1)
        self.assertFalse(result["sufficient"])
        self.assertEqual(same_doi[1]["shared_origin_indicator"], "same_declared_doi")
        trial_texts = {"s1": "Trial NCT12345678 reported a decrease.",
                       "s2": "A decrease was reported for nct12345678."}
        same_trial = classified("", "", trial_texts)
        self.assertEqual(same_trial[1]["shared_origin_indicator"], "shared_evidence_trial_id")
        self.assertFalse(C.sufficiency(same_trial, {"s1", "s2"}, proposition="fact")["sufficient"])
        distinct = classified(first, '<meta name="citation_doi" content="10.1234/other">', excerpts)
        self.assertNotEqual(distinct[0]["group"], distinct[1]["group"])  # identity alone is not evidence of independence
        bad = C.research_page_metadata(first + '<meta name="citation_doi" content="10.1234/other">')
        self.assertEqual((bad["doi"], bad["doi_status"]), (None, "conflicting"))
        invalid = C.research_page_metadata('<meta name="citation_doi" content="not-a-doi">')
        self.assertEqual((invalid["doi"], invalid["doi_status"]), (None, "invalid"))
        long_doi = C.research_page_metadata('<meta name="citation_doi" content="10.1234/' + 'x' * 260 + '">')
        self.assertEqual((long_doi["doi"], long_doi["doi_status"]), (None, "invalid"))
        conflict = C.research_page_metadata(first + '<meta name="citation_doi" content="not-a-doi">')
        self.assertEqual((conflict["doi"], conflict["doi_status"]), (None, "conflicting"))
        self.assertEqual(C.trial_identifiers("NCT12345678 NCT123456789 XNCT12345678"), {"NCT12345678"})

    def test_declared_doi_survives_fetch_and_evidence_reading(self):
        claim = "The trial reported a decrease."
        def get(url):
            passage = ("The trial reported a decrease in a measured marker." if "one" in url else
                       "Investigators described a reduced marker in their trial.")
            raw = '<html><head><meta name="citation_doi" content="10.1234/synthetic"></head><body><p>' + passage + '</p></body></html>'
            return {"http_status": 200, "final_url": url, "raw": raw, "raw_bytes": raw.encode(),
                    "content_type": "text/html", "error": None, "truncated": False}
        fetch = C.IntegratedFetch(get)
        pages = [fetch("https://one.example/paper"), fetch("https://two.example/paper")]
        packet = C.read(claim, pages, {}, P)
        self.assertEqual(len(packet["spans"]), 2)
        rows = C.classify_sources(packet, None, {p["source_id"]: p["quote"] for p in packet["spans"]}, claim)
        self.assertEqual({row["document_doi"] for row in rows}, {"10.1234/synthetic"})
        self.assertEqual(len({row["group"] for row in rows}), 1)

    def test_document_confirmation_is_not_independent_fact_verification(self):
        rows = rows_for([("in", "https://example.org/paper", True)], {"in": "In this study we found a result."}, "This study reports a result.")
        self.assertTrue(C.sufficiency(rows, {"in"}, proposition="document_content", input_document_target=True)["sufficient"])
        self.assertFalse(C.sufficiency(rows, {"in"}, proposition="fact", input_document_target=True)["sufficient"])
        self.assertFalse(C.sufficiency(rows, {"in"}, proposition="document_content", input_document_target=False)["sufficient"])
        self.assertEqual(C.sufficiency(rows, {"in"}, proposition="document_content", input_document_target=True)["independent_group_count"], 0)

    def test_explicit_input_study_report_can_be_confirmed_without_self_corroboration(self):
        url = "https://example.org/paper"
        claim = "This study reports that the cells changed."
        body = "Research Article\n\nThis study reports that the cells changed under the tested conditions."
        def supported(by_url):
            evidence = by_url[url][0]
            return T.reply("supported", [T.unit("U1", claim, "supported", [evidence], kind="fact", consistency="exact", material_difference=False)], [evidence])
        out, _, _ = run_c(claim, {url: ("Study", body)}, T.Scripted(supported), input_url=url, max_rounds=0)
        self.assertEqual(out["label"], "supported")
        self.assertEqual(out["verification"]["unit_sufficiency"]["U1"]["independent_group_count"], 0)

    def test_paired_study_report_and_generalization_with_identical_evidence(self):
        """Synthetic judge replies isolate the gate; they are not evidence of model accuracy."""
        url = "https://example.org/paper"
        body = "Research Article\n\nThe study reports that treatment reduced markers by 10% in mice."
        cases = [
            ("This study reports a 10% reduction in mice.", "supported", "supported", "exact", False, None),
            ("This study reports a 20% reduction in mice.", "refuted", "contradicted", "discrepant", True, None),
            ("The treatment reduced markers by 10% in humans.", "supported", "supported", "exact", False,
             {"dimension": "subject", "relation": "different", "claim_quote": "humans", "evidence_quote": "mice"}),
            ("The treatment reduces markers by 10% in all animals.", "supported", "supported", "exact", False,
             {"dimension": "generalization", "relation": "unclear", "claim_quote": "all animals", "evidence_quote": "mice"}),
        ]
        for claim, raw, relation, consistency, difference, check in cases:
            with self.subTest(claim=claim):
                def reply(by_url):
                    eid = by_url[url][0]
                    extra = {"study_scope_checks": [{**check, "evidence_id": eid}]} if check else {}
                    unit = T.unit("U1", claim, relation, [eid], kind="fact", consistency=consistency,
                                  material_difference=difference, **extra)
                    return T.reply(raw, [unit], [eid])
                out, _, _ = run_c(claim, {url: ("Study", body)}, T.Scripted(reply), input_url=url, max_rounds=0)
                expected = raw if check is None else "insufficient_evidence"
                self.assertEqual(out["label"], expected, out["verification"]["adjudication"])
                self.assertEqual(out["verification"]["adjudication"]["latest_judge_verdict"], raw)
                self.assertEqual(out["verification"]["unit_sufficiency"]["U1"]["independent_group_count"], 0)

    def test_retracted_research_is_excluded_but_unknown_is_not_asserted_clear(self):
        self.assertEqual(C.research_document_hints({"body": "Research article. This article has been retracted."})["publication_status"], "retraction_notice_present")
        self.assertEqual(C.research_document_hints({"body": "Research article. We measured a result."})["publication_status"], "unknown")
        self.assertEqual(C.research_document_hints({"body": "Review article discussing a research article."})["document_type_hint"], "review_hint")
        rows = rows_for([("s", "https://example.gov/research", False)], {"s": "A claim."}, "A claim.")
        rows[0]["research_document_hints"] = {"publication_status": "retraction_notice_present"}
        result = C.sufficiency(rows, {"s"}, proposition="fact", unit={"consistency":"exact"})
        self.assertFalse(result["sufficient"])
        self.assertEqual(result["excluded_publication_notice_sources"], ["s"])

    def test_study_scope_diagnostics_preserve_model_and_metadata_uncertainty(self):
        url = "https://www.nature.com/articles/example-paper"
        quote = "In this study we found that the cells changed under the experimental condition."
        source = C._source_row({"source_id":"s", "url":url, "provenance":"round1"}, P)
        rd = {"sources":[source], "pages":{"s":{"body":"Research Article\n" + quote, "title":"Study"}},
              "spans":[{"source_id":"s", "evidence_id":"ev_1111111111111111", "quote":quote}]}
        ledger = C.EvidenceLedger()
        ledger.units = {"U1":{"text":"Cells changed under the experimental condition.", "relation":"supported", "kind":"fact", "consistency":"exact", "evidence_ids":["ev_1111111111111111"]}}
        result = C.assess("Cells changed under the experimental condition.", None, rd, ledger)["unit_sufficiency"]["U1"]
        hint = result["research_scope_diagnostics"][0]
        self.assertEqual(hint["document_type_hint"], "research_article_hint")
        self.assertEqual(hint["publication_status"], "unknown")
        self.assertEqual(hint["scope"], "model_marked_exact")
        self.assertEqual(hint["claim_scope_cues"]["population_or_setting"], [])
        self.assertFalse(result["sufficient"])  # an unverified hint alone cannot prove general scientific claims

    def test_study_scope_cues_distinguish_human_animal_and_unknown(self):
        self.assertEqual(C.study_scope_cues("The treatment benefits patients.")["population_or_setting"], ["human"])
        self.assertEqual(C.study_scope_cues("The effect was observed in mice in vivo.")["population_or_setting"], ["mouse", "animal_model"])
        self.assertEqual(C.study_scope_cues("No population was specified.")["population_or_setting"], [])


    def test_distinct_scholarly_documents_are_not_automatically_independent(self):
        urls = [("s1", "https://www.nature.com/articles/example-one?code=one", False),
                ("s2", "https://www.nature.com/articles/example-two?code=two", False)]
        rows = rows_for(urls, {"s1": "First article.", "s2": "Second article."}, "A measured biological effect.")
        self.assertNotEqual(rows[0]["scholarly_document_key"], rows[1]["scholarly_document_key"])
        result = C.sufficiency(rows, {"s1", "s2"}, proposition="fact")
        self.assertEqual(len(result["scholarly_documents"]), 2)
        self.assertFalse(result["sufficient"])
        self.assertIn("independence not established", result["basis"])
        self.assertEqual(C.scholarly_document_key("https://www.nature.com/articles/example-one?different=yes"), rows[0]["scholarly_document_key"])
        self.assertIsNone(C.scholarly_document_key("https://nature.com.evil.example/articles/example-one"))

    def test_exact_copied_report_is_one_provenance_group(self):
        claim = "The trial reported that treatment lowered a measured marker."
        same = "The investigators found a decrease in the measured marker among trial participants."
        rows = rows_for([("s1", "https://example-one.org/a", False), ("s2", "https://example-two.org/b", False)],
                        {"s1": same, "s2": same}, claim)
        result = C.sufficiency(rows, {"s1", "s2"}, proposition="fact", unit={"consistency": "exact"})
        self.assertEqual(result["independent_group_count"], 1)
        self.assertFalse(result["sufficient"])

    @unittest.expectedFailure
    def test_paraphrased_reports_of_same_trial_do_not_establish_independence(self):
        """Known limitation: distinct hostnames are currently treated as independent origins."""
        claim = "The trial reported that treatment lowered a measured marker."
        texts = {"s1": "The Northlake trial reported a ten percent decrease in the measured marker.",
                 "s2": "A ten percent reduction in the marker was reported by the Northlake trial."}
        rows = rows_for([("s1", "https://example-one.org/a", False), ("s2", "https://example-two.org/b", False)], texts, claim)
        result = C.sufficiency(rows, {"s1", "s2"}, proposition="fact", unit={"consistency": "exact"})
        self.assertFalse(result["sufficient"], "two paraphrases of one trial do not establish two independent origins")

    def test_validation_failure_categories_do_not_include_model_content(self):
        errors = ["evidence_id secret-claim-fragment is not in the supplied evidence", "no evidence_id was cited",
                  "unrecognized error containing sensitive words"]
        categories = C.validation_failure_categories(errors)
        self.assertEqual(categories, ["no citation", "other validation error", "unknown citation"])
        self.assertNotIn("secret", str(categories))

    def test_unread_bibliography_is_not_direct_evidence(self):
        spans = [{"evidence_id": "e1", "source_id": "s1", "quote": "The observatory measured a value of 12 units."},
                 {"evidence_id": "e2", "source_id": "s2", "quote": "Smith (2020). Study of the measurement. Journal 2, pp. 3-4. Paper not opened."}]
        sem = {"cited_evidence_ids": ["e1", "e2"], "cited_sources": ["s1", "s2"],
               "explanation": "All sources explicitly confirm the measurement.", "limitations": [],
               "units": {"units": [{"id": "U1", "relation": "supported", "evidence_ids": ["e1", "e2"]}]}}
        out = C.exclude_unread_references(sem, spans)
        self.assertEqual(out["cited_evidence_ids"], ["e1"])
        self.assertEqual(out["cited_sources"], ["s1"])
        self.assertEqual(out["units"]["units"][0]["evidence_ids"], ["e1"])
        self.assertNotIn("All sources", out["explanation"])
        self.assertEqual(out["excluded_unread_references"], ["e2"])
        self.assertFalse(C._unread_bibliography("The 2020 paper reports the observatory measured 12 units."))

    def test_standalone_reference_title_is_excluded_without_discarding_results_prose(self):
        reference = "Journal of Clinical Measurements 2021: Marker levels predict disease in adults [observational study with low certainty]"
        result = "The 2021 observational study found that marker levels predicted disease in adults."
        self.assertTrue(C._unread_bibliography(reference))
        self.assertFalse(C._unread_bibliography(result))
        self.assertFalse(C._unread_bibliography("Journal of Clinical Measurements 2021: We measured lower markers in adults [observational study]"))
        spans = [{"evidence_id": "e1", "source_id": "s1", "quote": result},
                 {"evidence_id": "e2", "source_id": "s1", "quote": reference}]
        sem = {"cited_evidence_ids": ["e1", "e2"], "units": {"units": [
            {"id": "U1", "relation": "supported", "evidence_ids": ["e1", "e2"]}]}}
        filtered = C.exclude_unread_references(sem, spans)
        self.assertEqual(filtered["cited_evidence_ids"], ["e1"])
        self.assertEqual(filtered["units"]["units"][0]["relation"], "supported")

    def test_source_gap_does_not_repin_current_source_or_reference_title(self):
        claim = "Marker levels predict cardiovascular disease in adults."
        state = C.VerificationState(claim, None)
        state.ledger.units = {"U1": {"text": claim, "relation": "contradicted", "material": True}}
        state.provenance = {"unit_sufficiency": {"U1": {"relevant": True, "sources": [{"class": "secondary"}],
                                                        "direct_sources": ["current"]}}}
        gaps = C.find_gaps(state, state.ledger, {"reasons": ["evidence_not_sufficient_for_contradiction:U1(one group)"],
                                                "clarification_required": False}, {"spans": [1]}, None)
        self.assertEqual(gaps[0]["exclude_sources"], ["current"])
        prose = "A study reported that marker levels predict cardiovascular disease in adults."
        ref = "Medical Research Journal 2021: Marker levels predict cardiovascular disease in adults [observational study]"
        pages = [{"source_id": "current", "title": "Report", "body": prose, "fetch_status": "ok"},
                 {"source_id": "other", "title": "Report", "body": ref, "fetch_status": "ok"}]
        self.assertEqual(C.fetched_not_selected(gaps, {"passages": []}, pages), [])
        pages[1]["body"] = prose
        pins = C.fetched_not_selected(gaps, {"passages": []}, pages)
        self.assertEqual([p["source_id"] for p in pins], ["other"])
        self.assertEqual(pins[0]["quote"], prose)

    def test_unread_bibliography_alone_cannot_support_or_refute(self):
        span = {"evidence_id": "e1", "source_id": "s1", "quote": "Jones (2020). A study. doi 10.1234/example. Paper not opened."}
        sem = {"cited_evidence_ids": ["e1"], "units": {"units": [{"id": "U1", "relation": "contradicted", "evidence_ids": ["e1"]}]}}
        result = C.exclude_unread_references(sem, [span])
        self.assertEqual(result["units"]["units"][0]["relation"], "unverified")
        self.assertEqual(result["units"]["units"][0]["evidence_ids"], [])

    def test_unread_reference_removes_scope_checks_tied_to_it(self):
        span = {"evidence_id": "e1", "source_id": "s1", "quote": "Jones (2020). A study. doi 10.1234/example. Paper not opened."}
        sem = {"cited_evidence_ids": ["e1"], "units": {"units": [{"id": "U1", "relation": "supported", "evidence_ids": ["e1"],
            "study_scope_checks": {"status": "grounded", "checks": [{"evidence_id": "e1", "relation": "same"}]}}]}}
        scope = C.exclude_unread_references(sem, [span])["units"]["units"][0]["study_scope_checks"]
        self.assertEqual((scope["status"], scope["checks"]), ("not_provided", []))

    def test_filtered_explanation_uses_retained_quote_and_final_verdict(self):
        claim = "The North Lake is visible from the moon."
        spans = [{"evidence_id": "kept", "quote": "The North Lake is not visible from the moon."},
                 {"evidence_id": "excluded", "quote": "The North Lake is visible from the moon."}]
        sem = {"cited_evidence_ids": ["kept"]}
        text = C.filtered_explanation(claim, "refuted", sem, spans)
        self.assertIn("contradicts the claim", text)
        self.assertIn("The North Lake is not visible from the moon.", text)
        self.assertNotIn("“The North Lake is visible from the moon.”", text)
        uncertain = C.filtered_explanation(claim, "insufficient_evidence", sem, spans)
        self.assertIn("does not establish a decisive verdict", uncertain)
        self.assertNotIn("contradicts the claim", uncertain)

    def test_refutation_never_quotes_repeated_claim_as_contrary_evidence(self):
        claim = "The North Lake is visible from the moon."
        sem = {"cited_evidence_ids": ["e1"]}
        text = C.filtered_explanation(claim, "refuted", sem, [{"evidence_id": "e1", "quote": claim}])
        self.assertNotIn("One cited passage states", text)

    def test_pin_prefers_comparative_prose_over_keyword_fragment(self):
        claim = "The north lake is smaller than the south lake."
        paragraph = "The North Lake is substantially larger than the South Lake by surface area."
        body = "Overview\n\n" + paragraph + "\n\nnorth lake south lake"
        page = {"source_id": "s1", "title": "Lakes", "body": body, "fetch_status": "ok"}
        pins = C.fetched_not_selected([{"type": "original_source_needed", "unit": "U1", "text": claim}], {"passages": []}, [page])
        self.assertEqual(len(pins), 1)
        self.assertEqual(pins[0]["quote"], paragraph)
        self.assertEqual(pins[0]["quote"], body[pins[0]["start"]:pins[0]["end"]])

    def test_exact_material_contradiction_still_requires_sufficient_source(self):
        def reply_from(url):
            def build(by_url):
                evidence = by_url[url][0]
                return T.reply("refuted", [T.unit("U1", T.QCLAIM, "contradicted", [evidence], kind="fact", consistency="exact", material_difference=True)], [evidence])
            return build
        official, _, _ = run_c(T.QCLAIM, T.pages_quake(), T.Scripted(reply_from(T.OFFICIAL)), max_rounds=0)
        self.assertEqual(official["label"], "refuted")
        secondary, _, _ = run_c(T.QCLAIM, T.pages_quake(), T.Scripted(reply_from(T.NEWS)), max_rounds=0)
        self.assertEqual(secondary["label"], "insufficient_evidence")
        self.assertTrue(any(x.startswith("evidence_not_sufficient_for_contradiction") for x in secondary["verification"]["adjudication"]["reasons"]))

    def test_structured_heading_keeps_nearby_subject_and_exact_source_text(self):
        claim = "Mira West was a film actor."
        body = "Reference index\n\nMira West - Actors and Actresses\n\nNationality:\n\nBritish.\n\nFilms as Actor:\n\n2005 Example Film (actor)."
        page = {"source_id": "s1", "title": "Mira West - Actors and Actresses - Films as Actor", "body": body, "fetch_status": "ok"}
        start = body.index("Mira West")
        rd = {"passages": [{"source_id": "s1", "start": start, "end": start + len("Mira West - Actors and Actresses")}]}
        gaps = [{"type": "original_source_needed", "unit": "U1", "text": claim}]
        pins = C.fetched_not_selected(gaps, rd, [page])
        self.assertEqual(len(pins), 1)
        self.assertIn("Mira West", pins[0]["quote"])
        self.assertIn("Films as Actor:", pins[0]["quote"])
        self.assertEqual(pins[0]["quote"], body[pins[0]["start"]:pins[0]["end"]])
        self.assertEqual(C.fetched_not_selected(gaps, {"passages": [{"source_id": "s1", "start": 0, "end": len(body)}]}, [page]), [])
        self.assertEqual(C.fetched_not_selected(gaps, rd, [{**page, "provenance": "input_document"}]), [])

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
    def test_long_duplicate_titles_are_deferred_without_dropping_candidates(self):
        title = "A detailed investigation of marker effects across separate populations"
        candidates = [
            {"url": "https://one.example/a", "title": title + " - Publisher"},
            {"url": "https://mirror.example/a", "title": title + " | Repository"},
            {"url": "https://two.example/b", "title": "Another independent description of different observed marker outcomes"},
            {"url": "https://three.example/c", "title": "A brief report"},
            {"url": "https://four.example/d", "title": "A brief report"},
        ]
        ranked = C.prioritize(candidates, "An unrelated claim.", P)
        self.assertEqual([c["url"] for c in ranked], [candidates[i]["url"] for i in (0, 2, 3, 4, 1)])
        self.assertEqual(len(ranked), len(candidates))
        self.assertEqual(C._candidate_title_key("https://example.org/a/long/path/that/is/not/a/title"), "")

    def test_title_deduplication_never_demotes_a_stronger_priority_band(self):
        claim = "The national survey reports twelve coastal towns in the region."
        title = "The national survey reports twelve coastal towns in the region"
        candidates = [{"url": "https://news.example/a", "title": title},
                      {"url": "https://agency.gov/a", "title": title},
                      {"url": "https://news2.example/a", "title": title}]
        ranked = C.prioritize(candidates, claim, P)
        self.assertEqual(ranked[0]["url"], "https://agency.gov/a")
        self.assertEqual({c["url"] for c in ranked}, {c["url"] for c in candidates})

    CLAIM = "The ABCD agency reported that the reservoir held 12 billion litres in 2021."

    def test_initial_queries_seek_original_source_within_existing_budget(self):
        queries = C.initial_queries(self.CLAIM)
        self.assertEqual(len(queries), C.MAX_ROUND1_QUERIES)
        self.assertNotIn("official primary source", queries[0])
        self.assertTrue(queries[1].endswith("official primary source"))
        self.assertIn("ABCD", queries[1])
        self.assertEqual(C.initial_queries(""), [])

    def test_source_query_supports_short_chinese_and_long_inputs(self):
        short = C.initial_queries("Mars rotates")
        self.assertEqual(short, ["Mars rotates", "Mars rotates official primary source"])
        chinese = C.initial_queries("某机构于2020年成立")
        self.assertEqual(chinese, ["某机构于2020年成立", "某机构于2020年成立 官方 原始来源"])
        long_query = C.initial_queries("word " * 200)[1]
        self.assertLessEqual(len(long_query), 400)
        self.assertTrue(long_query.endswith("official primary source"))

    def test_official_word_in_search_snippet_does_not_grant_authority(self):
        fake = {"url": "https://unknown.example/report", "title": "Official primary source report",
                "snippet": "official primary source reservoir 12 billion litres 2021"}
        result = C.prioritize([fake], self.CLAIM, P)
        self.assertEqual(result[0]["priority_band"], 1)
        self.assertFalse(C.authority_hint(fake["url"], P)["official"])

    def test_unused_initial_results_are_read_when_followup_queries_are_duplicates(self):
        urls = [f"https://site{i}.example/report" for i in range(4)]
        body = "Records show Quakeland has magnitude 8 earthquakes every 14 years on average. " * 5
        pages = {urls[0]: ("Report", body), urls[3]: ("Other report", body)}
        search = T.Search(hits_for=lambda q: [{"url": u, "title": "Report", "quote": body} for u in urls])
        def unanswered(by_url):
            return T.reply("insufficient_evidence", [T.unit("U1", T.QCLAIM, "unverified", [], kind="fact", consistency="not_addressed")], [])
        with mock.patch.object(C, "find_gaps", return_value=[{"type": "original_source_needed", "unit": "U1", "text": T.QCLAIM}]), mock.patch.object(C, "gap_queries", return_value=[]), mock.patch.object(C, "fetched_not_selected", return_value=[]) as pin_check:
            out, searched, fetched = run_c(T.QCLAIM, pages, T.Scripted(unanswered, unanswered), search=search)
        step = out["investigation"]["rounds"][0]
        self.assertEqual(step["mode"], "remaining_initial_candidates")
        self.assertEqual(step["new_urls"], [urls[3]])
        self.assertIn(urls[3], fetched.urls)
        self.assertEqual(len(searched.queries), C.MAX_ROUND1_QUERIES)
        self.assertLessEqual(len(step["new_urls"]), C.MAX_NEW_PAGES_PER_ROUND)
        self.assertEqual(out["accounting"]["followup_judge"], 1)
        self.assertEqual(pin_check.call_count, 2)  # existing pages, then newly fetched pages
        self.assertEqual(out["label"], "insufficient_evidence")

    def test_insufficient_source_gap_reads_unused_search_result_before_reusing_same_source(self):
        urls = [f"https://site{i}.example/report" for i in range(4)]
        current = ("A monitoring report states that Quakeland has a magnitude 8 earthquake every 13 years. "
                   "The catalog describes measurements from several stations.")
        new = ("An independent monitoring group reports that Quakeland has a magnitude 8 earthquake every 13 years. "
               "The group examined its own records.")
        pages = {urls[0]: ("Report", current), urls[3]: ("New report", new)}
        search = T.Search(hits_for=lambda q: [{"url": u, "title": "Report"} for u in urls])
        def first(by_url):
            eid = by_url[urls[0]][0]
            return T.reply("refuted", [T.unit("U1", T.QCLAIM, "contradicted", [eid], kind="fact",
                                               consistency="discrepant", material_difference=True)], [eid])
        def second(by_url):
            ids = [by_url[urls[0]][0], by_url[urls[3]][0]]
            return T.reply("refuted", [T.unit("U1", T.QCLAIM, "contradicted", ids, kind="fact",
                                               consistency="discrepant", material_difference=True)], ids)
        out, searched, fetched = run_c(T.QCLAIM, pages, T.Scripted(first, second), search=search)
        step = out["investigation"]["rounds"][0]
        self.assertEqual(step["mode"], "remaining_initial_candidates")
        self.assertEqual(step["new_urls"], [urls[3]])
        self.assertIn(urls[3], fetched.urls)
        self.assertEqual(len(searched.queries), C.MAX_ROUND1_QUERIES)
        self.assertEqual(out["accounting"]["followup_judge"], 1)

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
