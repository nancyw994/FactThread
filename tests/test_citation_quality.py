"""P2 scope/qualifier warnings, P3 IE-reason faithfulness warnings and the four-dimension record.
Offline: no search, fetch or model call.

v5 records come from tests/fixtures/citation_quality_v5_cases.json (development fixtures). The P4 prompt experiment is
tested in tests/test_prompt_experiment_p4.py.
"""

from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import citation_audit  # noqa: E402
import citation_quality as cq  # noqa: E402
import verdicts  # noqa: E402

FX = json.loads((ROOT / "tests" / "fixtures" / "citation_quality_cases.json").read_text(encoding="utf-8"))["records"]



def ref(quote: str, sid: str = "src_aaaaaaaaaaaa") -> dict:
    return {"source_id": sid, "quote": quote, "start": 0, "end": len(quote)}


def codes(record: dict) -> list[str]:
    return [w["code"] for w in cq.warnings_for(record)["warnings"]]


class ScopeQualifierP2(unittest.TestCase):
    def test_fs39_fires_in_both_systems(self) -> None:
        for name in ("Candidate_fs39", "Baseline_fs39"):
            items = cq.warnings_for(FX[name])["warnings"]
            self.assertTrue(items, name)
            self.assertEqual({w["code"] for w in items}, {"scope_qualifier_mismatch"})
            quals = " ".join(w["cited_qualifier"] for w in items)
            self.assertIn("since Velmoran reunification", quals)
            self.assertEqual(items[0]["claim_scope_kind"], "superlative_in_history")

    def test_restricted_claim_or_all_time_wording_does_not_fire(self) -> None:
        q = [ref("Voter turnout in the German federal election of 23 February 2025 was 82.5%, the highest since German reunification.")]
        self.assertEqual(cq.scope_warnings("German turnout in 2025 was 82.5%, the highest since reunification.", "supported", q), [])
        q2 = [ref("German federal election turnout in 2025 was 82.5%, the highest since records began in 1949.")]
        self.assertEqual(cq.scope_warnings("German turnout in 2025 was 82.5%, the highest in history.", "supported", q2), [])

    def test_only_supported_verdicts_are_checked(self) -> None:
        q = [ref("German federal election turnout was 82.5%, the highest since 1990.")]
        claim = "German federal election turnout was 82.5%, the highest ever."
        self.assertTrue(cq.scope_warnings(claim, "supported", q))
        for verdict in ("refuted", "insufficient_evidence", "conflicting_evidence", None):
            self.assertEqual(cq.scope_warnings(claim, verdict, q), [], verdict)

    def test_one_of_and_first_since(self) -> None:
        q = [ref("The WMO confirmed that 2031 was one of the three warmest years on record for Velmora.")]
        self.assertTrue(cq.scope_warnings("2031 was the warmest year on record for Velmora, the WMO said.", "supported", q))
        q2 = [ref("Mira Selt became the first Velmoran woman to win the Varnholt Prize since 1988.")]
        self.assertTrue(cq.scope_warnings("Mira Selt was the first Velmoran woman ever to win the Varnholt Prize.", "supported", q2))

    def test_first_claim_ignores_an_unrelated_first_since_sentence(self) -> None:
        q = [ref("Shai Gilgeous-Alexander was the first Canadian Finals MVP. It was the first Game 7 since 2016.")]
        self.assertEqual(cq.scope_warnings("Shai Gilgeous-Alexander was the first Canadian NBA Finals MVP.", "supported", q), [])

    def test_unrelated_reference_is_ignored(self) -> None:
        q = [ref("Bus fares in Brno rose to the highest level since 2010.")]
        self.assertEqual(cq.scope_warnings("German turnout in 2025 was 82.5%, the highest ever.", "supported", q), [])


class IeReasonP3(unittest.TestCase):
    def test_fs09_fires_on_6_9(self) -> None:
        items = cq.warnings_for(FX["Candidate_fs09"])["warnings"]
        self.assertEqual([w["code"] for w in items], ["ie_reason_unfaithful"])
        self.assertEqual(items[0]["absent_numbers"], ["6.9"])

    def test_known_misses_and_clean_reasons(self) -> None:
        # fs32 (date attribution) and Baseline fs30 (wrong negative statement) are NOT caught: stated limitation.
        for name in ("Candidate_fs32", "Baseline_fs30", "Candidate_fs13", "Candidate_fs14", "Candidate_fs08"):
            self.assertEqual(codes(FX[name]), [], name)

    def test_negated_and_claim_clauses_are_skipped(self) -> None:
        refs = [ref("The bridge reopened in March 2031.")]
        for text in ("The evidence does not confirm the 12 million cost.",
                     "The claim states that repairs cost 12 million; the evidence confirms only the reopening.",
                     "No source mentions the 12 million cost."):
            self.assertEqual(cq.ie_reason_warnings("insufficient_evidence", text, refs), [], text)

    def test_positive_clause_with_absent_number_and_name(self) -> None:
        refs = [ref("The Harbor Bridge reopened in March 2031.")]
        out = cq.ie_reason_warnings("insufficient_evidence",
                                    "The excerpt confirms that the Harbor Bridge reopened on 4 March 2031 at a cost of 12 million "
                                    "approved by Mayor Ostrava, but it does not mention the contractor.", refs)
        self.assertEqual(len(out), 1)
        self.assertIn("12 million", out[0]["absent_numbers"])
        self.assertIn("4", out[0]["absent_numbers"])
        self.assertIn("ostrava", out[0]["absent_names"])

    def test_month_abbreviation_partial_names_apostrophes_and_claim_years(self) -> None:
        refs = [ref("Chelsea beat PSG 3-0 at MetLife Stadium. Jul 13, 2025 - Reuters. Sawe made his move in the Galerie d'Apollon.")]
        text = ("The evidence confirms Chelsea won 3-0 at MetLife Stadium on 13 July 2025. "
                "The evidence states that Sabastian Sawe made his move in the Galerie d'Apollon.")
        self.assertEqual(cq.ie_reason_warnings("insufficient_evidence", text, refs, claim="... 13 July 2025 ..."), [])
        refs2 = [ref("On 29 March, rescuers pulled 44 survivors.")]
        self.assertEqual(cq.ie_reason_warnings("insufficient_evidence", "The evidence provides 44 survivors on 29 March 2025.",
                                               refs2, claim="Rescuers on 29 March 2025 ..."), [])

    def test_only_insufficient_evidence_is_checked(self) -> None:
        refs = [ref("x")]
        for verdict in ("supported", "refuted", None):
            self.assertEqual(cq.ie_reason_warnings(verdict, "The evidence confirms 99 balloons.", refs), [])



LABELS = json.loads((ROOT / "tests" / "fixtures" / "p3_structured_label_cases.json").read_text(encoding="utf-8"))["cases"]


class StructuredLabelsP3(unittest.TestCase):
    """Labels a reply uses to organise its explanation ("Subclaim 1", "Subclaim 2:", "Verified:") are not statements
    about the evidence. Regression for the P4 run (2026-12-01): R2 B flagged "1"/"subclaim", R3 B flagged "subclaim"."""

    def _warn(self, case: dict) -> list:
        return cq.ie_reason_warnings(case["verdict"], case["explanation"], case["refs"], case["sources"], claim=case["claim"])

    def test_r2_b_and_r3_b_outputs_are_not_flagged(self) -> None:
        for name in ("R2_B", "R3_B"):
            self.assertIn("Subclaim 1", LABELS[name]["explanation"], name)
            self.assertEqual(self._warn(LABELS[name]), [], name)

    def test_numbered_and_status_labels_are_ignored(self) -> None:
        refs = [ref("The Harbor Bridge reopened in March 2031 after repairs.")]
        for text in ("Subclaim 1: the evidence confirms the Harbor Bridge reopened in March 2031.",
                     "Subclaim 2 (reopening) is supported by the evidence, which states it reopened in March 2031.",
                     "Verified: the evidence states the Harbor Bridge reopened in March 2031.",
                     "- Supported: The excerpt confirms the reopening. Part 3) The evidence confirms repairs.",
                     "Unverified: the evidence confirms nothing about the 12 million cost.",
                     "The claim contains two material subclaims; Subclaim 2 is not addressed."):
            self.assertEqual(cq.ie_reason_warnings("insufficient_evidence", text, refs), [], text)

    def test_labels_do_not_hide_real_absent_values(self) -> None:
        refs = [ref("The Harbor Bridge reopened in March 2031 after repairs.")]
        out = cq.ie_reason_warnings("insufficient_evidence",
                                    "Subclaim 1: the evidence confirms the bridge cost 12 million and was opened by Mayor Ostrava.", refs)
        self.assertEqual(len(out), 1)
        self.assertIn("12 million", out[0]["absent_numbers"])
        self.assertNotIn("1", out[0]["absent_numbers"])
        self.assertIn("ostrava", out[0]["absent_names"])
        out = cq.ie_reason_warnings("insufficient_evidence", "Verified: the evidence confirms Mayor Ostrava opened it.", refs)
        self.assertIn("ostrava", out[0]["absent_names"])

    def test_fs09_true_positive_still_fires_with_a_label(self) -> None:
        rec = copy.deepcopy(FX["Candidate_fs09"])
        rec["explanation"] = "Subclaim 1: " + rec["explanation"]
        items = cq.warnings_for(rec)["warnings"]
        self.assertEqual([w["code"] for w in items], ["ie_reason_unfaithful"])
        self.assertEqual(items[0]["absent_numbers"], ["6.9"])

class Fs37Mechanism(unittest.TestCase):
    """Absence treated as contradiction (v5 fs37, both systems). Not catchable by P2/P3 (covered by the P4 experiment,
    tests/test_prompt_experiment_p4.py). This test pins that P2/P3 do not claim to catch it."""

    def test_p2_p3_do_not_claim_to_catch_fs37(self) -> None:
        for name in ("Candidate_fs37", "Baseline_fs37"):
            self.assertEqual(FX[name]["verdict"], "refuted")
            self.assertEqual(codes(FX[name]), [], name)


def _evidence_id_record(base: dict) -> dict:
    rec = copy.deepcopy(base)
    rec.update({"citation_passed": True, "judge_status": "completed", "validation_status": "passed",
                "reading": {"version": "adaptive-reading-1", "citation_protocol": "evidence_id"}})
    return rec


class DisplayOnly(unittest.TestCase):
    def setUp(self) -> None:
        self.l1 = patch.object(citation_audit, "layer1", lambda record, bodies=None: {"version": "t", "status": "passed", "failures": []})
        self.l1.start()

    def tearDown(self) -> None:
        self.l1.stop()

    def test_warnings_never_change_label_or_rule_in_any_mode(self) -> None:
        for name in ("Candidate_fs39", "Candidate_fs09"):
            on = _evidence_id_record(FX[name])
            off = copy.deepcopy(on)
            off.pop("reading")
            for mode in citation_audit.MODES:
                a, b = verdicts.assess(on, citation_l2=mode), verdicts.assess(off, citation_l2=mode)
                self.assertEqual((a["label"], a["rule"], a["reason_code"]), (b["label"], b["rule"], b["reason_code"]), (name, mode))
                self.assertEqual(a["audit_l2"], b["audit_l2"])
                self.assertEqual(a["audit_warnings"]["status"], "warned")
                self.assertEqual(a["audit_warnings"]["effect"], "display_only")
                self.assertNotIn("audit_warnings", b)
                self.assertNotIn("citation_quality", b)
                self.assertEqual({k: v for k, v in a.items() if k not in ("audit_warnings", "citation_quality")}, b)

    def test_layer2_reasons_and_version_are_unchanged(self) -> None:
        self.assertEqual(citation_audit.AUDIT_VERSION, "citation-audit-l2-1")
        rec = FX["Candidate_fs39"]
        out = citation_audit.audit(rec["claim"], rec["verdict"], rec["evidence_refs"])
        self.assertNotIn("scope_qualifier_mismatch", out["reasons"])

    def test_four_dimension_record(self) -> None:
        a = verdicts.assess(_evidence_id_record(FX["Candidate_fs39"]))
        q = a["citation_quality"]
        self.assertEqual(q["version"], cq.RECORD_VERSION)
        self.assertEqual(set(q) - {"version", "citations"}, {"authenticity", "relevance", "verdict_sufficiency", "claim_coverage"})
        self.assertEqual(q["authenticity"]["status"], "passed")
        self.assertEqual(q["authenticity"]["decided_by"], "code")
        self.assertEqual(q["verdict_sufficiency"]["status"], "unrated")
        self.assertEqual(q["verdict_sufficiency"]["hints"], ["scope_qualifier_mismatch", "scope_qualifier_mismatch"])
        self.assertEqual(q["claim_coverage"]["status"], "unrated")
        self.assertEqual(q["claim_coverage"]["relations"], ["supported", "contradicted", "unverified"])
        self.assertTrue(all(c["evidence_id"] for c in q["citations"]))



if __name__ == "__main__":
    unittest.main()
