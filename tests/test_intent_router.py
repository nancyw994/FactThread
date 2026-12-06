"""Sprint 1 D: deterministic intent router (web/intent_router.py). Pure functions; no model, no network."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("web", "pipeline", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import intent_router as r  # noqa: E402
from network_guard import NoNetworkTestCase  # noqa: E402

URL = "https://example.com/offline/varnholt-prize-2031"
PDF = {"upload_id": "0123456789abcdef", "kind": "pdf", "filename": "report.pdf"}
DONE = {"active_run_id": "run1", "active_run_status": "done"}
RUNNING = {"active_run_id": "run1", "active_run_status": "running"}
LONG = " ".join(f"Sentence number {i} says the Civic Party won {160 + i} seats in Norland." for i in range(5))

# (payload, context, state, intent, rule)
TABLE = [
    ({"text": "Mira Selt won the Varnholt Prize in Geology in 2031."}, None, "ready", "check_claim", "R13-single-claim"),
    ({"text": "check this: Mira Selt won the Varnholt Prize."}, None, "ready", "check_claim", "R13-single-claim"),
    ({"text": "Mira Selt won the Varnholt Prize in 2031."}, DONE, "ready", "check_claim", "R13-single-claim"),
    ({"text": "hi"}, None, "needs_clarification", "ambiguous", "R12-too-short"),
    ({"text": ""}, None, "invalid", "unknown", "R1-empty"),
    ({"text": "The Civic Party won 169 seats. It needed 172 for a majority."}, None, "needs_clarification",
     "ambiguous", "R11-few-sentences"),
    ({"text": LONG}, None, "ready", "check_document", "R10-long-text"),
    ({"urls": [URL]}, None, "needs_clarification", "ambiguous", "R9-material-no-instruction"),
    ({"attachments": [PDF]}, None, "needs_clarification", "ambiguous", "R9-material-no-instruction"),
    ({"text": "fact-check this article", "urls": [URL]}, None, "ready", "check_document", "R8-check-document"),
    ({"text": "check the claims in this file", "attachments": [PDF]}, None, "ready", "check_document",
     "R8-check-document"),
    ({"text": "who published this source?", "urls": [URL]}, None, "ready", "inspect_source", "R6-inspect"),
    ({"text": "Is it true that Mira Selt won the Varnholt Prize?", "urls": [URL]}, None, "unsupported",
     "check_claim", "R7-claim-against-given-source"),
    ({"text": "use this as evidence", "attachments": [PDF]}, DONE, "ready", "followup", "R3-followup"),
    ({"text": "add this as evidence", "attachments": [PDF]}, DONE, "ready", "followup", "R3-followup"),
    ({"text": "is this page reliable?", "urls": [URL]}, None, "ready", "inspect_source", "R6-inspect"),
    ({"text": "recheck"}, DONE, "ready", "recheck", "R2-recheck"),
    ({"text": "recheck"}, RUNNING, "unsupported", "recheck", "R2-recheck-running"),
    ({"text": "compare the evidence"}, DONE, "ready", "followup", "R3-followup"),
    ({"text": "find the primary source"}, DONE, "ready", "followup", "R3-followup"),
    # Sprint 2: questions about the saved record are answered from it (no model, no new task)
    ({"text": "why?"}, DONE, "ready", "record_answer", "R2a-record-answer"),
    ({"text": "Show evidence"}, DONE, "ready", "record_answer", "R2a-record-answer"),
    ({"text": "show sources"}, DONE, "ready", "record_answer", "R2a-record-answer"),
    ({"text": "What is uncertain?"}, DONE, "ready", "record_answer", "R2a-record-answer"),
    ({"text": "Explain the warning"}, DONE, "ready", "record_answer", "R2a-record-answer"),
    ({"text": "Show original excerpt"}, DONE, "ready", "record_answer", "R2a-record-answer"),
    ({"text": "why?"}, RUNNING, "unsupported", "record_answer", "R2a-record-running"),
    ({"text": "Why do you think the Civic Party result of 169 seats in the Norland Assembly is not established by "
              "the cited passages at all?"}, DONE, "unsupported", "followup", "R3-explain"),
    ({"text": "show evidence"}, None, "needs_clarification", "ambiguous", "R4-followup-without-record"),
    ({"text": "why?"}, None, "needs_clarification", "ambiguous", "R4-followup-without-record"),
    ({"text": "recheck it"}, None, "needs_clarification", "ambiguous", "R4-followup-without-record"),
    ({"urls": [URL, URL + "-2"]}, None, "unsupported", "unknown", "R0-multi-material"),
    # explicit choices (buttons / clarification answers)
    ({"text": "Mira Selt won.", "intent": "check_claim"}, None, "ready", "check_claim", "X-check-claim"),
    ({"urls": [URL], "intent": "inspect_source"}, None, "ready", "inspect_source", "X-inspect"),
    ({"text": "some pasted text to inspect", "intent": "inspect_source"}, None, "unsupported", "inspect_source",
     "X-inspect-text"),
    ({"urls": [URL], "intent": "check_document"}, None, "ready", "check_document", "X-check-document"),
    ({"text": "again", "intent": "recheck"}, DONE, "ready", "recheck", "X-recheck"),
    ({"text": "again", "intent": "recheck"}, None, "invalid", "recheck", "X-no-record"),
    ({"intent": "record_answer", "answer_type": "sources"}, DONE, "ready", "record_answer", "X-record-answer"),
    ({"intent": "record_answer", "answer_type": "sources"}, None, "invalid", "record_answer", "X-no-record"),
    ({"intent": "record_answer", "text": "hmm"}, DONE, "invalid", "record_answer", "X-answer-type"),
]


class Sprint2RouterTests(NoNetworkTestCase):
    def test_answer_types(self) -> None:
        cases = {"why?": "why", "Show evidence": "evidence", "Show sources": "sources",
                 "What is uncertain?": "uncertain", "Explain the warning": "warning",
                 "Show original excerpt": "excerpt", "为什么": "why", "显示来源": "sources"}
        for text, kind in cases.items():
            with self.subTest(text=text):
                d = r.route(r.parse_request({"text": text}), DONE)
                self.assertEqual((d.intent, d.target["answer"], d.target["run_id"]), ("record_answer", kind, "run1"))
                # a record answer offers, but never starts, the tasks that need new evidence
                self.assertEqual([o["target"]["followup_type"] for o in d.options], ["recheck", "challenge"])

    def test_followup_cues_still_create_tasks(self) -> None:
        for text, ftype in (("compare the evidence", "compare_evidence"), ("find the primary source", "find_primary_source"),
                            ("are you sure?", "challenge")):
            d = r.route(r.parse_request({"text": text}), DONE)
            self.assertEqual((d.intent, d.target["followup_type"]), ("followup", ftype), text)

    def test_url_only_gets_check_this_article_as_the_default_suggestion(self) -> None:
        d = r.route(r.parse_request({"text": URL}))
        self.assertEqual(d.state, "needs_clarification")       # suggested, never auto-started
        self.assertEqual([(o["label"], o["default"]) for o in d.options],
                         [("Check this article", True), ("Only inspect the source", False)])
        d = r.route(r.parse_request({"attachments": [PDF]}))
        self.assertEqual(d.options[0]["label"], "Check this document")
        self.assertTrue(d.options[0]["default"])
        d = r.route(r.parse_request({"text": "hmm " + URL}))
        self.assertFalse(any(o["default"] for o in d.options))

    def test_document_claim_targets(self) -> None:
        payload = {"text": "show sources", "target_article_id": "b1639de1bb874098", "target_candidate_id": "c2"}
        d = r.route(r.parse_request(payload), RUNNING)       # the article claim, not the running run
        self.assertEqual(d.target, {"kind": "record", "article_id": "b1639de1bb874098", "candidate_id": "c2",
                                    "answer": "sources"})
        d = r.route(r.parse_request(dict(payload, text="recheck")), None)
        self.assertEqual((d.intent, d.target.get("article_id"), d.target["followup_type"]),
                         ("recheck", "b1639de1bb874098", "recheck"))
        for bad in ({"target_article_id": "../x", "target_candidate_id": "c1"},
                    {"target_article_id": "b1639de1bb874098", "target_candidate_id": "x"},
                    {"answer_type": "vibes"}):
            with self.assertRaises(ValueError):
                r.parse_request(dict({"text": "why"}, **bad))


class RouterTableTests(NoNetworkTestCase):
    def test_routing_table(self) -> None:
        for payload, ctx, state, intent, rule in TABLE:
            with self.subTest(payload=payload, ctx=ctx):
                d = r.route(r.parse_request(payload), ctx)
                self.assertEqual((d.state, d.intent, d.rule), (state, intent, rule), d.reason)

    def test_modality_is_separate_from_intent(self) -> None:
        cases = [(["text"], {"text": "a b c d"}), (["url"], {"urls": [URL]}), (["pdf"], {"attachments": [PDF]}),
                 (["image"], {"attachments": [dict(PDF, kind="image", filename="x.png")]}),
                 (["text", "url"], {"text": "inspect", "urls": [URL]}),
                 (["text", "url"], {"text": f"what about {URL}"}),   # a URL inside the text is material too
                 (["text", "pdf"], {"text": "check it", "attachments": [PDF]})]
        for modality, payload in cases:
            with self.subTest(modality=modality):
                self.assertEqual(r.parse_request(payload).modality, modality)
        # same modality, different intents: modality never decides the intent on its own
        intents = {r.route(r.parse_request({"text": t, "urls": [URL]})).intent
                   for t in ("fact-check this article", "who published this source?")}
        self.assertEqual(intents, {"check_document", "inspect_source"})

    def test_not_ready_decisions_carry_options_or_a_capability(self) -> None:
        for payload, ctx, state, _, rule in TABLE:
            d = r.route(r.parse_request(payload), ctx)
            if d.state == "needs_clarification" and rule not in ("R12-too-short", "X-no-record",
                                                                 "R4-followup-without-record"):
                self.assertTrue(d.options, rule)
            if d.state == "unsupported":
                self.assertTrue(d.capability, rule)

    def test_an_uploaded_file_with_an_evidence_cue_becomes_upload_evidence(self) -> None:
        d = r.route(r.parse_request({"text": "use this as evidence", "attachments": [PDF]}), DONE)
        self.assertEqual((d.target["followup_type"], d.target["upload_id"], d.target["run_id"]),
                         ("upload_evidence", PDF["upload_id"], "run1"))

    def test_mode_is_kept_and_validated(self) -> None:
        for mode in ("quick", "deep", "research"):
            d = r.route(r.parse_request({"text": "Mira Selt won the Varnholt Prize in 2031.", "mode": mode}))
            self.assertEqual(d.mode, mode)
        with self.assertRaises(ValueError):
            r.parse_request({"text": "x", "mode": "turbo"})

    def test_bad_payloads_are_rejected(self) -> None:
        for bad in ({"urls": ["ftp://x"]}, {"attachments": [{"kind": "pdf"}]}, {"intent": "summarise", "text": "x"},
                    {"attachments": [{"upload_id": "0123456789abcdef", "kind": "exe"}]}, "not a dict"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                r.parse_request(bad)

    def test_router_is_deterministic(self) -> None:
        for payload, ctx, *_ in TABLE:
            a = r.route(r.parse_request(payload), ctx).public()
            b = r.route(r.parse_request(payload), ctx).public()
            self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()
