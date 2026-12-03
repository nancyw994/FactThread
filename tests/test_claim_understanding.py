"""Structured Claim Understanding V1 (pipeline/claim_understanding.py): representation, validation, identity,
fidelity, context grounding and logical aggregation. Synthetic text and hand-written semantic responses only;
no model and no network. Passing says the deterministic layer behaves as designed, not that any model
decomposes claims well."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "web", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import claim_understanding as cu  # noqa: E402
import eval_claim_understanding as dev  # noqa: E402
import ingest_document  # noqa: E402
from network_guard import no_network  # noqa: E402

S = cu.SEMANTIC_SCHEMA


def candidate(text: str, quote: str, normalized: str | None = None, cid: str = "c1", fact_type: str = "checkable_fact") -> dict:
    start = text.index(quote)
    return {"id": cid, "source_quote": quote, "source_ranges": [[start, start + len(quote)]],
            "normalized_claim": normalized or quote, "fact_type": fact_type}


def one(text: str, quote: str, normalized: str | None = None, semantic: dict | None = None, **kw) -> dict:
    return cu.understand_candidates(text, [candidate(text, quote, normalized, **kw)], semantic_response=semantic)["claims"][0]


def codes(claim: dict) -> list[str]:
    return [w["code"] for w in claim["fidelity_warnings"]] + \
        [w["code"] for s in claim["atomic_subclaims"] for w in s["fidelity_warnings"]]


class DevelopmentSetTests(unittest.TestCase):
    def test_every_development_case_meets_its_expectations(self) -> None:
        with no_network() as guard:
            report = dev.evaluate()
        self.assertEqual(guard.attempts, [])
        failed = [r for r in report["rows"] if not r["passed"]]
        self.assertEqual(failed, [])
        self.assertGreaterEqual(report["cases"], 30)
        categories = {c["category"] for c in json.loads(dev.DEV_SET.read_text(encoding="utf-8"))["cases"]}
        for needed in ("simple", "compound", "temporal", "numerical", "comparative", "causal", "attributed",
                       "conditional", "ambiguous"):
            self.assertIn(needed, categories)

    def test_the_development_set_is_labelled_as_such(self) -> None:
        data = json.loads(dev.DEV_SET.read_text(encoding="utf-8"))
        self.assertIn("DEVELOPMENT SET", data["purpose"])
        self.assertIn("Not an evaluation set", data["purpose"])


class RepresentationTests(unittest.TestCase):
    TEXT = "The archive opened in 2001. It holds more than 40,000 maps, and it employs 12 people."

    def test_all_fields_are_present_and_unknown_stays_unknown_without_semantics(self) -> None:
        c = one(self.TEXT, "The archive opened in 2001.")
        for field in ("claim_id", "parent_claim_id", "source_text", "source_spans", "normalized_claim", "atomic_subclaims",
                      "entities", "relations", "temporal_scope", "quantities", "quantifiers", "comparisons", "negation",
                      "modality", "analogy", "attribution", "existing_fact_type", "assertion_kind", "context_dependencies",
                      "logical_structure", "grounding_status", "fidelity_warnings", "decomposition_status", "field_provenance"):
            self.assertIn(field, c)
        self.assertEqual(c["relations"], cu.UNKNOWN)
        self.assertEqual(c["assertion_kind"], cu.UNKNOWN)
        self.assertEqual(c["field_provenance"]["atomic_subclaims"], cu.UNKNOWN)
        self.assertEqual(c["atomic_subclaims"], [])
        self.assertEqual(c["existing_fact_type"], "checkable_fact")      # label from extraction kept unchanged
        self.assertNotIn("verdict", json.dumps(c))

    def test_no_time_expression_means_unknown_scope_not_timeless(self) -> None:
        c = one("Bees can see ultraviolet light.", "Bees can see ultraviolet light.")
        self.assertEqual(c["temporal_scope"], {"status": cu.UNKNOWN, "expressions": []})

    def test_quantities_keep_value_scale_unit_and_qualifier(self) -> None:
        got = cu.quantities("It travels over 13.5 billion years, about 560 kilometers, and 49+ years; Voyager 1 is named.")
        self.assertEqual([(q["value"], q["unit"], q["qualifier"]) for q in got],
                         [(13.5e9, "years", "more_than"), (560.0, "kilometers", "about"), (49.0, "years", "more_than")])

    def test_a_number_inside_a_name_is_not_a_quantity(self) -> None:
        self.assertEqual(cu.quantities("CSF 2.0 and Voyager 1 were discussed."), [])

    def test_modal_inside_an_embedded_question_is_not_the_claims_modality(self) -> None:
        self.assertEqual(cu.modality("The guide does not prescribe how outcomes should be achieved.")["kinds"], ["assertive"])
        self.assertEqual(cu.modality("Outcomes should be achieved quickly.")["kinds"], ["normative"])

    def test_source_spans_are_exact_slices_and_carry_pdf_pages(self) -> None:
        page_one = "The archive opened in 2001. "
        document = {"ok": True, "kind": "pdf", "text": self.TEXT, "pages": [
            {"page": 1, "method": "text_layer", "char_start": 0, "char_end": len(page_one)},
            {"page": 2, "method": "text_layer", "char_start": len(page_one), "char_end": len(self.TEXT)}]}
        cands = [candidate(self.TEXT, "The archive opened in 2001."),
                 candidate(self.TEXT, "It holds more than 40,000 maps", "The archive holds more than 40,000 maps.", cid="c2")]
        result = cu.understand_candidates(self.TEXT, cands, document=document, locate=ingest_document.locate)
        pages = [[p for s in c["source_spans"] for p in s["pages"]] for c in result["claims"]]
        self.assertEqual(pages, [[1], [2]])
        for c in result["claims"]:
            for s in c["source_spans"] + c["context_spans"]:
                self.assertEqual(self.TEXT[s["start"]:s["end"]], s["text"])
        pronoun = result["claims"][1]
        # "it" -> "the archive": the antecedent is a common noun, not a name; the deterministic layer does not
        # guess it, so the claim stays requires_context until a semantic response cites the context.
        self.assertEqual(pronoun["grounding_status"], "requires_context")
        self.assertEqual(pronoun["context_dependencies"][0]["resolution"]["status"], "unresolved")
        self.assertEqual(pronoun["source_spans"][0]["text"], "It holds more than 40,000 maps")

    def test_mismatched_ranges_are_refused(self) -> None:
        bad = {"id": "c1", "source_quote": "opened in 2001", "source_ranges": [[0, 5]], "normalized_claim": "x"}
        result = cu.understand_candidates(self.TEXT, [bad])
        self.assertEqual(result["claims"], [])
        self.assertIn("do not match", result["errors"][0]["error"])

    def test_user_claim_uses_the_claim_as_its_own_source(self) -> None:
        result = cu.understand_user_claim("Unemployment fell to 3.9 percent in May 2024.")
        c = result["claims"][0]
        self.assertEqual(c["source"]["kind"], "user_claim")
        self.assertEqual(c["source_spans"][0]["text"], "Unemployment fell to 3.9 percent in May 2024.")
        self.assertEqual(c["temporal_scope"]["status"], "explicit")
        self.assertEqual(c["quantities"][0]["unit"], "percent")
        self.assertEqual(c["grounding_status"], "directly_grounded")
        with self.assertRaises(ValueError):
            cu.understand_user_claim("   ")


class IdentityAndDedupTests(unittest.TestCase):
    TEXT = "Lake Varo is 12 km long and 3 km wide."

    def test_same_span_different_propositions_have_different_ids(self) -> None:
        a = {"parent_claim_id": "p", "normalized_claim": "Lake Varo is 12 km long.", "source_spans": [{"start": 0, "end": 38}]}
        b = {"parent_claim_id": "p", "normalized_claim": "Lake Varo is 3 km wide.", "source_spans": [{"start": 0, "end": 38}]}
        self.assertNotEqual(cu.identity_key(a), cu.identity_key(b))
        kept, merged = cu.dedupe([a, b, dict(a)])
        self.assertEqual(len(kept), 2)
        self.assertEqual(len(merged), 1)

    def test_identity_includes_polarity_and_modality_not_only_words(self) -> None:
        base = {"normalized_claim": "x", "source_spans": [{"start": 0, "end": 3}]}
        self.assertNotEqual(cu.identity_key(dict(base, negation={"cues": [{"text": "not"}]})), cu.identity_key(base))
        self.assertNotEqual(cu.identity_key(dict(base, modality={"kinds": ["normative"]})), cu.identity_key(base))

    def test_candidate_level_dedup_merges_only_identical_claims(self) -> None:
        cands = [candidate(self.TEXT, self.TEXT, cid="c1"), candidate(self.TEXT, self.TEXT, cid="c2"),
                 candidate(self.TEXT, self.TEXT, "Lake Varo is 3 km wide.", cid="c3")]
        result = cu.understand_candidates(self.TEXT, cands)
        self.assertEqual([c["source"]["candidate_id"] for c in result["claims"]], ["c1", "c3"])
        self.assertEqual(result["merged_duplicates"][0]["kept"], result["claims"][0]["claim_id"])
        self.assertEqual(result["claims"][0]["merged_provenance"][0]["candidate_id"], "c2")

    def test_ids_are_stable_across_runs(self) -> None:
        first = one(self.TEXT, self.TEXT)["claim_id"]
        self.assertEqual(one(self.TEXT, self.TEXT)["claim_id"], first)
        self.assertTrue(first.startswith("cu-"))


class SemanticValidationTests(unittest.TestCase):
    TEXT = "Mara Lind founded the Fjord Trust in 2004. The trust manages 30 reserves."

    def sem(self, **claim) -> dict:
        return {"schema": S, "claims": [dict({"candidate_id": "c1", "logical_operator": "atomic"}, **claim)]}

    def test_wrong_schema_is_reported_and_nothing_is_attached(self) -> None:
        result = cu.understand_candidates(self.TEXT, [candidate(self.TEXT, "The trust manages 30 reserves.")],
                                          semantic_response={"schema": "other", "claims": []})
        self.assertTrue(result["semantic_response"]["errors"])
        self.assertEqual(result["claims"][0]["semantic"]["status"], "absent")

    def test_subclaim_quote_outside_its_parent_rejects_the_block(self) -> None:
        c = one(self.TEXT, "The trust manages 30 reserves.", semantic=self.sem(subclaims=[
            {"text": "Mara Lind founded the Fjord Trust.", "source_quotes": ["Mara Lind founded the Fjord Trust"], "role": "whole"}]))
        self.assertEqual(c["semantic"]["status"], "rejected")
        self.assertEqual(c["decomposition_status"], "decomposition_rejected")
        self.assertEqual(c["atomic_subclaims"], [])
        self.assertTrue(any("outside the parent" in e for e in c["semantic"]["errors"]))

    def test_unknown_enum_values_become_unknown_not_invented(self) -> None:
        c = one(self.TEXT, "The trust manages 30 reserves.", semantic=self.sem(assertion_kind="breaking_news", subclaims=[
            {"text": "The trust manages 30 reserves.", "source_quotes": ["The trust manages 30 reserves."], "role": "headline",
             "extra": 1}]))
        self.assertEqual(c["semantic"]["status"], "validated")
        self.assertEqual(c["assertion_kind"], cu.UNKNOWN)
        self.assertEqual(c["atomic_subclaims"][0]["role"], cu.UNKNOWN)
        self.assertTrue(any("ignored unknown field" in n for n in c["semantic"]["notes"]))

    def test_relations_must_connect_grounded_entities(self) -> None:
        c = one(self.TEXT, "Mara Lind founded the Fjord Trust in 2004.", semantic=self.sem(subclaims=[
            {"text": "Mara Lind founded the Fjord Trust in 2004.", "source_quotes": ["Mara Lind founded the Fjord Trust in 2004."],
             "role": "whole", "entities": [{"text": "Mara Lind", "type": "person"}, {"text": "Fjord Trust", "type": "organization"}],
             "relations": [{"subject": "Mara Lind", "predicate": "founded", "object": "Fjord Trust"},
                           {"subject": "Oslo", "predicate": "hosts", "object": "Fjord Trust"}]}]))
        self.assertEqual(c["relations"], [{"subject": "Mara Lind", "predicate": "founded", "object": "Fjord Trust", "method": "semantic"}])
        self.assertTrue(any("relation" in n for n in c["semantic"]["notes"]))

    def test_shared_response_can_point_at_its_claim_by_quote(self) -> None:
        sem = {"schema": S, "claims": [{"source_quote": "The trust manages 30 reserves.", "logical_operator": "atomic",
                                        "subclaims": [{"text": "The Fjord Trust manages 30 reserves.",
                                                       "source_quotes": ["The trust manages 30 reserves."], "role": "whole"}]}]}
        result = cu.understand_candidates(self.TEXT, [candidate(self.TEXT, "The trust manages 30 reserves.", cid="c7")],
                                          semantic_response=sem)
        self.assertEqual(result["claims"][0]["semantic"]["status"], "validated")


class FidelityTests(unittest.TestCase):
    def test_added_place_is_unsupported_but_a_name_restored_from_the_same_sentence_is_grounded(self) -> None:
        text = "After the storm, the Harbour Board reopened the pier on Monday."
        c = one(text, "reopened the pier on Monday", "The Harbour Board reopened the pier on Monday.")
        self.assertEqual(c["grounding_status"], "context_resolved")
        c2 = one(text, "reopened the pier on Monday", "The Harbour Board reopened the pier in Dover on Monday.")
        self.assertEqual(c2["grounding_status"], "unsupported_normalization")
        self.assertIn("unsupported_addition", codes(c2))

    def test_a_name_from_nearby_sentences_needs_a_check(self) -> None:
        text = "The Harbour Board met on Friday. Later, more than 200 boats returned, during a week of calm weather."
        c = one(text, "more than 200 boats returned", "More than 200 boats returned to the Harbour Board pier.")
        self.assertIn("addition_needs_context_check", codes(c))
        self.assertEqual(c["grounding_status"], "requires_context")

    def test_analogy_marker_changes_are_flagged_at_two_strengths(self) -> None:
        text = "The coat is like having a heater in your pocket."
        literal = one(text, text, "The coat is a heater in your pocket.")
        self.assertIn("analogy_literalized", codes(literal))
        self.assertEqual(literal["grounding_status"], "meaning_changing_normalization")
        reworded = one(text, text, "The coat is equivalent to a heater in your pocket.")
        self.assertIn("analogy_marker_changed", codes(reworded))
        self.assertNotIn("analogy_literalized", codes(reworded))

    def test_dropping_a_whole_clause_is_omission_not_meaning_change(self) -> None:
        text = "The hall is the largest venue in town, serving thousands of visitors every year."
        c = one(text, text, "The hall is the largest venue in town.")
        self.assertIn("content_omitted", codes(c))
        self.assertIn("quantifier_omitted_with_its_content", codes(c))
        self.assertEqual(c["grounding_status"], "directly_grounded")
        self.assertEqual(c["decomposition_status"], "possible_compound_not_decomposed")

    def test_noun_phrase_list_item_promoted_to_assertion_needs_context(self) -> None:
        text = "The kit has three parts:\n• Base Unit, which can be mounted on any wall."
        c = one(text, "Base Unit, which can be mounted on any wall.", "Base Unit can be mounted on any wall.")
        self.assertIn("fragment_promoted_to_assertion", codes(c))
        self.assertNotIn("possibility_modality_added", codes(c))
        self.assertEqual(c["grounding_status"], "requires_context")

    def test_uncovered_material_facts_are_reported_not_turned_into_claims(self) -> None:
        text = "The probe launched in 1977. Its last photo was taken from 3.7 billion miles away."
        result = cu.understand_candidates(text, [candidate(text, "The probe launched in 1977.")])
        self.assertEqual(len(result["claims"]), 1)
        self.assertEqual([u["quantities"] for u in result["uncovered_material_facts"]], [["3.7 billion miles"]])


class AggregationTests(unittest.TestCase):
    def test_and_uses_existing_labels_only(self) -> None:
        self.assertEqual(cu.aggregate("and", ["supported", "supported"])["label"], "supported")
        self.assertEqual(cu.aggregate("and", ["supported", "refuted"])["label"], "refuted")
        self.assertEqual(cu.aggregate("and", ["supported", "insufficient_evidence"])["label"], "insufficient_evidence")
        self.assertEqual(cu.aggregate("and", ["supported", "disputed"])["label"], "disputed")

    def test_causal_needs_the_link_itself(self) -> None:
        self.assertEqual(cu.aggregate("because", ["supported", "supported"])["label"], "insufficient_evidence")
        self.assertEqual(cu.aggregate("because", ["supported", "supported"], "supported")["label"], "supported")
        self.assertEqual(cu.aggregate("because", ["supported", "supported"], "refuted")["label"], "refuted")

    def test_disjunction_conditional_and_comparison_are_not_aggregated(self) -> None:
        for op in ("or", "if", "compare", "unknown", "atomic"):
            self.assertFalse(cu.aggregate(op, ["supported"])["aggregatable"])

    def test_new_labels_are_refused(self) -> None:
        with self.assertRaises(ValueError):
            cu.aggregate("and", ["directly_grounded"])


class FlagTests(unittest.TestCase):
    def test_default_off(self) -> None:
        self.assertFalse(cu.enabled({}))
        self.assertFalse(cu.enabled({cu.ENV: "off"}))
        self.assertFalse(cu.enabled({cu.ENV: "maybe"}))
        self.assertTrue(cu.enabled({cu.ENV: "on"}))



class CarryResolutionTest(unittest.TestCase):
    def test_subclaim_resolution_recorded_on_whole_claim(self) -> None:
        text = ("Kestrel 1 and Kestrel 2 left the bay in May. Now Kestrel 1 has reached the far reef. "
                "On June 2, it became the first boat to cross the strait.")
        quote = "On June 2, it became the first boat to cross the strait"
        cand = {"id": "c1", "source_quote": quote, "fact_type": "checkable_fact",
                "normalized_claim": "On June 2, Kestrel 1 became the first boat to cross the strait."}
        det = cu.understand_candidates(text, [cand])["claims"][0]
        self.assertEqual(det["context_dependencies"][0]["resolution"]["status"], "ambiguous")
        sem = {"schema": cu.SEMANTIC_SCHEMA, "claims": [{"candidate_id": "c1", "logical_operator": "atomic", "subclaims": [
            {"text": cand["normalized_claim"], "source_quotes": [quote], "role": "whole",
             "context": [{"quote": "Now Kestrel 1 has reached the far reef", "resolves": "it", "resolved_to": "Kestrel 1"}]}]}]}
        c = cu.understand_candidates(text, [cand], semantic_response=sem)["claims"][0]
        dep = c["context_dependencies"][0]
        self.assertEqual((dep["resolution"]["status"], dep["resolution"]["method"]), ("resolved", "via_subclaim"))
        self.assertEqual(c["grounding_status"], "context_resolved")
        self.assertNotIn("ambiguous_reference", [w["code"] for w in c["fidelity_warnings"]])
        self.assertEqual(c["context_spans"][0]["text"], "Now Kestrel 1 has reached the far reef")

if __name__ == "__main__":
    unittest.main()
