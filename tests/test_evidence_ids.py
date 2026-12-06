"""Evidence-ID citation protocol (pipeline/evidence_ids.py, ``evidence-id-1``). EXPERIMENTAL, isolated.

OFFLINE FIXTURES with invented names: no search, fetch or model call. Every ``complete`` is a scripted fixture.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "tests"))

import acquire_evidence  # noqa: E402
import citation_audit  # noqa: E402
import judge_evidence  # noqa: E402
import verdicts  # noqa: E402

CLAIM = "The Varnholt Prize in Geology was awarded to Mira Selt in 2031 for mapping the Ostrava Rift."
URL_A = "https://example.org/varnholt"
URL_B = "https://example.net/selt-profile"
P_GOOD = "In 2031 Mira Selt received the Varnholt Prize in Geology for her mapping of the Ostrava Rift."
P_OTHER = "The city council approved a new bus timetable for the winter season."
P_B = "Selt, a field geologist, was named the 2031 Varnholt laureate for mapping the Ostrava Rift."
BODY_A = "Varnholt Foundation news.\n\n" + P_GOOD + "\n\n" + P_OTHER + "\n"
BODY_B = "Profile.\n\n" + P_B + "\n"
SID_A, SID_B = "src_aaaaaaaaaaaa", "src_bbbbbbbbbbbb"
BODIES = {SID_A: BODY_A, SID_B: BODY_B}


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def passage(sid: str, body: str, text: str, url: str) -> dict:
    start = body.index(text)
    return {"source_id": sid, "url": url, "quote": text, "start": start, "end": start + len(text)}


PASSAGES = [passage(SID_A, BODY_A, P_GOOD, URL_A), passage(SID_A, BODY_A, P_OTHER, URL_A), passage(SID_B, BODY_B, P_B, URL_B)]
PAGES = [
    {"source_id": SID_A, "final_url": URL_A, "body": BODY_A, "content_sha256": sha(BODY_A)},
    {"source_id": SID_B, "final_url": URL_B, "body": BODY_B, "content_sha256": sha(BODY_B)},
]


def row(**over) -> dict:
    base = {
        "claim_id": "c1",
        "normalized_claim": CLAIM,
        "fact_type": "checkable_fact",
        "verification_scope": "external_fact",
        "status": "ready",
        "source": {"source_id": SID_A, "document_type": "webpage", "document_ref": URL_A, "is_complete": False},
        "sources": [{"source_id": SID_A, "url": URL_A, "independent": True}, {"source_id": SID_B, "url": URL_B, "independent": True}],
        "passages": copy.deepcopy(PASSAGES),
        "document": None,
    }
    base.update(over)
    return base


def spans():
    out, rejected = evidence_ids.build_spans(PASSAGES, BODIES, pages=PAGES)
    assert not rejected, rejected
    return out


class Scripted:
    """A fixture model: returns the scripted replies in order; raises if asked more often."""

    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, str]] = []

    def __call__(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        if len(self.calls) > len(self.replies):
            raise AssertionError("unexpected extra model call")
        return self.replies[len(self.calls) - 1]


def reply(verdict: str = "supported", ids=None, **extra) -> str:
    body = {"verdict": verdict, "attribution_check": "not_applicable", "content_check": verdict,
            "explanation": "fixture", "limitations": []}
    if ids is not None:
        body["evidence_ids"] = ids
    body.update(extra)
    return json.dumps(body)


import evidence_ids  # noqa: E402  (imported last on purpose: the shipped modules above must not need it)


class IdAssignmentTests(unittest.TestCase):
    def test_id_is_a_pure_function_of_document_and_offsets(self) -> None:
        a = evidence_ids.span_id(SID_A, sha(BODY_A), 10, 20)
        self.assertEqual(a, evidence_ids.span_id(SID_A, sha(BODY_A), 10, 20))
        self.assertRegex(a, evidence_ids.ID_PATTERN)
        self.assertNotEqual(a, evidence_ids.span_id(SID_A, sha(BODY_A), 10, 21))
        self.assertNotEqual(a, evidence_ids.span_id(SID_A, sha(BODY_A + "x"), 10, 20))
        self.assertNotEqual(a, evidence_ids.span_id(SID_B, sha(BODY_A), 10, 20))
        for bad in [(SID_A, sha(BODY_A), -1, 5), (SID_A, sha(BODY_A), 5, 4), (SID_A, sha(BODY_A), True, 5), ("", "h", 0, 1)]:
            with self.assertRaises(evidence_ids.EvidenceIdError):
                evidence_ids.span_id(*bad)

    def test_ids_are_stable_across_builds_and_packet_order(self) -> None:
        first = {s["evidence_id"]: s for s in spans()}
        again, _ = evidence_ids.build_spans(list(reversed(PASSAGES)), BODIES, pages=PAGES)
        self.assertEqual(first, {s["evidence_id"]: s for s in again})
        self.assertEqual(len(first), 3)

    def test_span_keeps_url_text_offsets_and_document_hash(self) -> None:
        good = spans()[0]
        self.assertEqual(good["source_id"], SID_A)
        self.assertEqual(good["url"], URL_A)
        self.assertEqual(good["quote"], P_GOOD)
        self.assertEqual(BODY_A[good["start"]:good["end"]], P_GOOD)
        self.assertEqual(good["content_sha256"], sha(BODY_A))
        self.assertEqual(good["id_version"], "evidence-id-1")

    def test_duplicates_collapse_to_one_id(self) -> None:
        got, rejected = evidence_ids.build_spans(PASSAGES + [dict(PASSAGES[0])], BODIES, pages=PAGES)
        self.assertEqual((len(got), rejected), (3, []))

    def test_untrustworthy_spans_get_no_id(self) -> None:
        shifted = dict(PASSAGES[0], start=PASSAGES[0]["start"] + 1)
        altered = dict(PASSAGES[0], quote=P_GOOD.replace("2031", "2030"))
        stranger = dict(PASSAGES[0], source_id="src_unknown")
        blank = {"source_id": SID_A, "quote": "", "start": 0, "end": 0}
        got, rejected = evidence_ids.build_spans([shifted, altered, stranger, blank, "x"], BODIES, pages=PAGES)
        self.assertEqual(got, [])
        self.assertEqual([r["code"] for r in rejected],
                         ["not_an_exact_slice", "not_an_exact_slice", "unknown_source", "not_an_exact_slice", "not_a_span"])
        tampered = [dict(PAGES[0], content_sha256=sha("other")), PAGES[1]]
        got, rejected = evidence_ids.build_spans(PASSAGES, BODIES, pages=tampered)
        self.assertEqual([s["source_id"] for s in got], [SID_B])
        self.assertEqual({r["code"] for r in rejected}, {"document_hash_mismatch"})


class PacketAndPromptTests(unittest.TestCase):
    def test_model_sees_ids_and_text_but_no_offsets(self) -> None:
        packet, _scope, blocked = judge_evidence._llm_packet(row(), BODIES, judge_evidence.EVIDENCE_CHAR_LIMIT)
        self.assertIsNone(blocked)
        view = evidence_ids.model_packet(packet, spans())
        self.assertNotIn("supplied_spans", view)
        self.assertEqual(view["citation_protocol"], "evidence-id-1")
        for item in view["evidence"]:
            self.assertEqual(set(item) - {"source_role", "full_document"}, {"evidence_id", "source_id", "text"})
        self.assertEqual(view["claim"], CLAIM)

    def test_prompt_delta_is_applied_in_memory_only(self) -> None:
        path = judge_evidence.JUDGE_PROMPT
        before = sha(path.read_text(encoding="utf-8"))
        text = evidence_ids.system_prompt()
        self.assertEqual(sha(path.read_text(encoding="utf-8")), before)
        self.assertIn('"evidence_ids":["ev_..."]', text)
        self.assertNotIn('"quote":"..."', text)
        self.assertIn("judge-evidence-ids-1", text)
        self.assertIn("Prompt version: judge-evidence-v2.", path.read_text(encoding="utf-8"))

    def test_prompt_drift_fails_loudly(self) -> None:
        with self.assertRaises(evidence_ids.EvidenceIdError):
            evidence_ids.system_prompt("a prompt that no longer has the expected lines")


class ReconstructionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.spans = spans()
        self.good = self.spans[0]

    def test_reconstruction_equals_the_stored_span_exactly(self) -> None:
        refs, failures = evidence_ids.reconstruct([self.good["evidence_id"]], self.spans)
        self.assertEqual(failures, [])
        ref = refs[0]
        for key in ("source_id", "quote", "start", "end", "url", "content_sha256", "evidence_id"):
            self.assertEqual(ref[key], self.good[key])
        self.assertEqual(BODY_A[ref["start"]:ref["end"]], ref["quote"])
        self.assertEqual(judge_evidence.validate_refs(refs, BODIES), [])
        self.assertTrue(acquire_evidence.quote_matches(BODY_A, ref["quote"], ref["start"], ref["end"]))

    def test_object_form_and_duplicates(self) -> None:
        eid = self.good["evidence_id"]
        refs, failures = evidence_ids.reconstruct([{"evidence_id": eid}, eid], self.spans)
        self.assertEqual((failures, len(refs)), ([], 1))

    def test_unknown_malformed_and_empty_references_are_rejected(self) -> None:
        other_doc = evidence_ids.span_id(SID_A, sha("another body"), 0, 10)
        cases = {
            "unknown": [other_doc],
            "malformed": ["ev_123"],
            "source id instead": [SID_A],
            "number": [3],
            "no id field": [{"source_id": SID_A, "quote": P_GOOD, "start": self.good["start"], "end": self.good["end"]}],
            "empty": [],
            "one bad among good": [self.good["evidence_id"], other_doc],
        }
        for name, cited in cases.items():
            with self.subTest(name):
                refs, failures = evidence_ids.reconstruct(cited, self.spans)
                self.assertEqual(refs, [])
                self.assertTrue(failures)

    def test_fabricated_text_or_offsets_next_to_a_valid_id_are_rejected(self) -> None:
        eid = self.good["evidence_id"]
        for name, extra in {
            "fabricated quote": {"quote": "Mira Selt won the Varnholt Prize in 2031."},
            "shifted offsets": {"start": self.good["start"] + 3},
            "other source": {"source_id": SID_B},
            "other url": {"url": "https://evil.example/x"},
        }.items():
            with self.subTest(name):
                refs, failures = evidence_ids.reconstruct([{"evidence_id": eid, **extra}], self.spans)
                self.assertEqual(refs, [])
                self.assertTrue(failures)
        same = {"evidence_id": eid, "quote": P_GOOD, "start": self.good["start"], "end": self.good["end"], "url": URL_A + "/"}
        refs, failures = evidence_ids.reconstruct([same], self.spans)
        self.assertEqual((failures, refs[0]["quote"]), ([], P_GOOD))

    def test_verify_catches_a_changed_body_after_reconstruction(self) -> None:
        refs, _ = evidence_ids.reconstruct([self.good["evidence_id"]], self.spans)
        self.assertEqual(evidence_ids.verify_refs(refs, BODIES), [])
        changed = {SID_A: BODY_A.replace("news", "NEWS"), SID_B: BODY_B}
        self.assertTrue(evidence_ids.verify_refs(refs, changed))
        forged = [dict(refs[0], evidence_id=self.spans[1]["evidence_id"])]
        self.assertTrue(evidence_ids.verify_refs(forged, BODIES))

    def test_verdict_outside_the_taxonomy_is_rejected(self) -> None:
        for verdict in ("conflicting_evidence", "true", ""):
            decision, failures = evidence_ids.check_reply(reply(verdict, [self.good["evidence_id"]]), self.spans, BODIES)
            self.assertTrue(any("verdict must be" in f for f in failures), verdict)
            self.assertEqual(decision["evidence_refs"], [])

    def test_non_json_reply_is_rejected(self) -> None:
        _decision, failures = evidence_ids.check_reply("I think it is true.", self.spans, BODIES)
        self.assertTrue(failures)


class JudgeAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.spans = spans()
        self.ids = [s["evidence_id"] for s in self.spans]

    def test_valid_id_reply_is_published_with_reconstructed_citations(self) -> None:
        model = Scripted(reply("supported", [self.ids[0], self.ids[2]]))
        judged = evidence_ids.judge_with_ids(row(), BODIES, complete=model, pages=PAGES)
        self.assertEqual(len(model.calls), 1)
        self.assertTrue(judged["publish"])
        self.assertEqual(judged["verdict"], "supported")
        self.assertEqual(judged["validation_status"], "passed")
        self.assertEqual([r["quote"] for r in judged["evidence_refs"]], [P_GOOD, P_B])
        self.assertEqual(judged["citation_protocol"]["version"], "evidence-id-1")
        system, user = model.calls[0]
        self.assertIn("evidence_id", system)
        self.assertIn(self.ids[0], user)
        self.assertNotIn('"start"', user.split("BEGIN_UNTRUSTED_DATA")[-1].split('"check_scope"')[0])
        # the shipped binding step (search_evidence._bind_citations) accepts the reconstructed refs as is
        import search_evidence

        bound, mismatches = search_evidence._bind_citations(judged["evidence_refs"], PAGES)
        self.assertEqual(mismatches, [])
        self.assertEqual([b["quote"] for b in bound], [P_GOOD, P_B])

    def test_one_repair_then_accept(self) -> None:
        bogus = evidence_ids.span_id(SID_A, sha("x"), 0, 1)
        model = Scripted(reply("refuted", [bogus]), reply("insufficient_evidence", [self.ids[1]]))
        judged = evidence_ids.judge_with_ids(row(), BODIES, complete=model, pages=PAGES)
        self.assertEqual(len(model.calls), 2)
        self.assertIn("not accepted", model.calls[1][1])
        self.assertEqual([r["purpose"] for r in judged["judge_requests"]], ["initial", "repair"])
        self.assertTrue(judged["judge_requests"][0]["validation_errors"])
        self.assertEqual(judged["verdict"], "insufficient_evidence")
        self.assertTrue(judged["publish"])

    def test_repeated_bad_ids_are_an_operational_failure_not_insufficient_evidence(self) -> None:
        legacy = json.dumps({"verdict": "supported", "evidence_refs": [
            {"source_id": SID_A, "quote": "Mira Selt won the prize.", "start": 0, "end": 24}]})
        model = Scripted(legacy, reply("supported", ["ev_" + "0" * 16]))
        judged = evidence_ids.judge_with_ids(row(), BODIES, complete=model, pages=PAGES)
        self.assertEqual(len(model.calls), 2)
        self.assertFalse(judged["publish"])
        self.assertIsNone(judged["verdict"])
        self.assertEqual(judged["validation_status"], "validation_failed")
        self.assertEqual(judged["evidence_refs"], [])

    def test_complete_is_required_and_never_bound_to_a_live_model(self) -> None:
        with self.assertRaises(evidence_ids.EvidenceIdError):
            evidence_ids.judge_with_ids(row(), BODIES, complete=None)  # type: ignore[arg-type]
        source = (ROOT / "pipeline" / "evidence_ids.py").read_text(encoding="utf-8")
        for live in ("_llm_client", "_bind_judge", "_live_complete", "os.environ", "urlopen", "import requests", "import socket"):
            self.assertNotIn(live, source)

    def test_rows_the_shipped_judge_would_not_send_make_no_call(self) -> None:
        model = Scripted()
        too_long = evidence_ids.judge_with_ids(row(), BODIES, complete=model, pages=PAGES, context_limit=10)
        self.assertFalse(too_long["publish"])
        not_ready = evidence_ids.judge_with_ids(row(status="no_passage"), BODIES, complete=model)
        self.assertFalse(not_ready["publish"])
        no_spans = evidence_ids.judge_with_ids(row(passages=[]), BODIES, complete=model)
        self.assertFalse(no_spans["publish"])
        self.assertEqual(model.calls, [])

    def test_untrustworthy_packet_span_stops_before_the_model(self) -> None:
        model = Scripted()
        bad = copy.deepcopy(PASSAGES)
        bad[0]["start"] += 1
        judged = evidence_ids.judge_with_ids(row(passages=bad), BODIES, complete=model, pages=PAGES)
        self.assertEqual(model.calls, [])
        self.assertEqual(judged["validation_status"], "validation_failed")
        self.assertEqual(judged["citation_protocol"]["rejected_spans"][0]["code"], "not_an_exact_slice")

    def test_input_article_role_survives_reconstruction(self) -> None:
        marked = copy.deepcopy(PASSAGES)
        marked[2]["source_role"] = "input_article"
        marked[2]["independent"] = False
        got, _ = evidence_ids.build_spans(marked, BODIES, pages=PAGES)
        model = Scripted(reply("supported", [got[2]["evidence_id"]]))
        judged = evidence_ids.judge_with_ids(row(passages=marked), BODIES, complete=model, pages=PAGES)
        self.assertEqual(judged["evidence_refs"][0]["source_role"], "input_article")
        self.assertIs(judged["evidence_refs"][0]["independent"], False)


def finished_record(judged: dict) -> dict:
    """The record shape ``verdicts.assess`` reads, built from an adapter result (what search_evidence would store)."""
    return {
        "id": "c1", "claim": CLAIM, "search_status": "ok", "fetch_status": "ok", "judge_status": "completed",
        "verdict": judged["verdict"], "citation_passed": judged["validation_status"] == "passed",
        "evidence_found": True, "created_at": "2026-11-29T10:00:00+00:00",
        "fetches": [{"url": p["final_url"], "final_url": p["final_url"], "fetch_status": "ok",
                     "content_sha256": p["content_sha256"]} for p in PAGES],
        "sources": [{"source_id": SID_A, "url": URL_A}, {"source_id": SID_B, "url": URL_B}],
        "passages": copy.deepcopy(PASSAGES),
        "evidence_refs": judged["evidence_refs"],
    }


class AuditStillAppliesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ids = [s["evidence_id"] for s in spans()]
        self.by_sha = {sha(BODY_A): BODY_A, sha(BODY_B): BODY_B}

    def test_layer1_and_layer2_pass_on_reconstructed_citations(self) -> None:
        judged = evidence_ids.judge_with_ids(row(), BODIES, complete=Scripted(reply("supported", [self.ids[0]])), pages=PAGES)
        rec = finished_record(judged)
        audited = evidence_ids.audit(rec, self.by_sha)
        self.assertEqual(audited["layer1"]["status"], "passed")
        self.assertEqual(audited["layer1"]["text_checked"], 1)
        self.assertEqual(audited["layer2"]["status"], "passed")
        out = verdicts.assess(rec, bodies=self.by_sha)
        self.assertEqual((out["label"], out["rule"], out["audit_l1"]["status"], out["audit_l2"]["status"]),
                         ("supported", "R4", "passed", "passed"))

    def test_a_real_id_for_an_unrelated_span_is_still_flagged_by_layer2(self) -> None:
        judged = evidence_ids.judge_with_ids(row(), BODIES, complete=Scripted(reply("supported", [self.ids[1]])), pages=PAGES)
        self.assertTrue(judged["publish"])  # the ID is real, so layer 1 passes ...
        rec = finished_record(judged)
        audited = evidence_ids.audit(rec, self.by_sha)
        self.assertEqual(audited["layer1"]["status"], "passed")
        self.assertEqual(audited["layer2"]["status"], "flagged")  # ... but the semantic audit still flags it
        self.assertIn("unrelated_citation", audited["layer2"]["reasons"])
        enforced = verdicts.assess(rec, bodies=self.by_sha, citation_l2="enforce")
        self.assertEqual((enforced["label"], enforced["rule"]), ("insufficient_evidence", "R10"))
        shown = verdicts.assess(rec, bodies=self.by_sha)
        self.assertEqual((shown["label"], shown["audit_l2"]["status"]), ("supported", "flagged"))


class IsolationTests(unittest.TestCase):
    def test_no_shipped_module_imports_the_experiment(self) -> None:
        # Production integration (2026-11-30): exactly one lazy import, inside acquire_url._judge_with_ids, reached only
        # for rows built from the adaptive packet (FACTTHREAD_ADAPTIVE_READING on; tests/test_adaptive_integration.py).
        hits = []
        for folder in ("pipeline", "web"):
            for path in sorted((ROOT / folder).glob("*.py")):
                if path.name in ("evidence_ids.py", "evidence_reasoning.py", "integrated_verification.py", "integrated_verification_candidate.py"):  # evidence_reasoning: experimental, flag off, imported by no shipped module (tests/test_evidence_reasoning.py)
                    # integrated_verification: experimental (FACTTHREAD_INTEGRATED_VERIFICATION, default off), imported by no shipped module (tests/test_integrated_verification.py)
                    continue
                lines = path.read_text(encoding="utf-8").splitlines()
                for number, line in enumerate(lines):
                    if re.search(r"\bevidence_ids\s+import|\bimport\s+evidence_ids\b|from\s+evidence_ids\b", line):
                        owner = next((re.match(r"def (\w+)", above).group(1) for above in reversed(lines[:number])
                                      if re.match(r"def \w+", above)), None)
                        hits.append((path.name, line.startswith((" ", "\t")), owner))
        self.assertEqual(hits, [("acquire_url.py", True, "_judge_with_ids")])

    def test_no_environment_flag_and_none_in_env_files(self) -> None:
        # Since the P4 prompt experiment (2026-11-30) the module reads exactly one flag, the default-off
        # FACTTHREAD_CITATION_PROMPT_EXPERIMENT (via recovery._flag), and nothing else from the environment.
        # t201u: plus the default-off FACTTHREAD_EVIDENCE_UNITS (verification-units prompt extension, same mechanism).
        source = (ROOT / "pipeline" / "evidence_ids.py").read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r"FACTTHREAD_[A-Z_]+", source)),
                         {"FACTTHREAD_CITATION_PROMPT_EXPERIMENT", "FACTTHREAD_EVIDENCE_UNITS"})
        self.assertNotIn("getenv", source)
        self.assertNotIn("os.environ", source)
        for name in (".env.example",):
            path = ROOT / name
            if path.exists():
                self.assertNotIn("EVIDENCE_ID", path.read_text(encoding="utf-8"))

    def test_shipped_judge_and_assess_are_unchanged_by_the_module(self) -> None:
        legacy = Scripted(json.dumps({"verdict": "supported", "attribution_check": "not_applicable",
                                      "content_check": "supported", "explanation": "x", "limitations": [],
                                      "evidence_refs": [{k: PASSAGES[0][k] for k in ("source_id", "quote", "start", "end")}]}))
        shipped = judge_evidence._judge_llm(row(), BODIES, legacy, judge_evidence.EVIDENCE_CHAR_LIMIT, None)
        self.assertTrue(shipped["publish"])
        self.assertNotIn("citation_protocol", shipped)
        self.assertNotIn('"evidence_id"', json.dumps(shipped))
        self.assertIn("supplied_spans", legacy.calls[0][1])
        self.assertEqual(legacy.calls[0][0], judge_evidence.JUDGE_PROMPT.read_text(encoding="utf-8"))
        from test_verdicts_and_cards import record

        rec = record()
        self.assertNotIn('"evidence_id"', json.dumps(verdicts.assess(copy.deepcopy(rec))))


if __name__ == "__main__":
    unittest.main()
