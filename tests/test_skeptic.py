"""Slice 6: counter-search arm and adjudication. Offline: search, fetch and the model are scripted stand-ins."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "web", "tests"):
    sys.path.insert(0, str(ROOT / sub))

import acquire_url  # noqa: E402
import injection  # noqa: E402
import check_server  # noqa: E402
import search_evidence  # noqa: E402
import skeptic  # noqa: E402
import verdicts  # noqa: E402
from schema_lite import validate  # noqa: E402

SCHEMA = json.loads((ROOT / "config" / "schemas" / "claim_card.v1.json").read_text(encoding="utf-8"))
CLAIM = "The Harbor Bridge reopened to traffic on 4 March 2025 after repairs on the main span."
PAGES = {
    "https://news.example/a": "The Harbor Bridge reopened to traffic on 4 March 2025 after repairs on the main span, the mayor said.",
    "https://other.example/b": "The Harbor Bridge reopened to traffic on 11 March 2025 after repairs on the main span, according to the port authority.",
    "https://gov.example/c": "Official record: the Harbor Bridge reopened to traffic on 4 March 2025 after repairs on the main span were signed off.",
    "https://gov.example/d": "Official record: the Harbor Bridge reopened to traffic on 11 March 2025 after repairs on the main span were signed off.",
}
QUERY_SYSTEM = skeptic.PROMPT.read_text(encoding="utf-8")


def html(url: str) -> dict:
    body = PAGES.get(url)
    if body is None:
        return {"http_status": 404, "final_url": url, "raw": "", "truncated": False, "error": "HTTP 404"}
    return {"http_status": 200, "final_url": url, "raw": f"<html><title>t</title><body><p>{body}</p></body></html>", "truncated": False, "error": None}


class Script:
    """Scripted search + model. ``rounds`` maps a targeted-round index to the pages it should surface."""

    def __init__(self, counter_pages=("https://other.example/b",), round_pages=(("https://gov.example/c",), ()), judge=None, query_reply=None):
        self.counter_pages, self.round_pages = counter_pages, round_pages
        self.queries: list[str] = []
        self.prompts: list[tuple[str, str]] = []
        self.judge_calls = 0
        self.query_reply = query_reply
        self.judge = judge or self._default_judge

    def search(self, query: str, limit: int):
        self.queries.append(query)
        if query.endswith(("official statement", "primary source")):
            urls = self.round_pages[0] if self.round_pages else ()
        elif query.endswith("official record") or "11 March" in query:
            urls = self.round_pages[1] if len(self.round_pages) > 1 else ()
        elif "XCOUNTER" in query:
            urls = self.counter_pages
        else:
            urls = ("https://news.example/a",)
        return [{"url": u, "title": "t", "quote": "snippet"} for u in urls], None

    def complete(self, system: str, user: str) -> str:
        self.prompts.append((system, user))
        if system == QUERY_SYSTEM:
            return self.query_reply if self.query_reply is not None else json.dumps(
                {"adversarial": "Harbor Bridge XCOUNTER actual date correction", "neutral": "Harbor Bridge XCOUNTER real date"})
        self.judge_calls += 1
        packet = injection.packet_from_user(user)
        return self.judge(packet)

    @staticmethod
    def _default_judge(packet: dict) -> str:
        spans = packet["supplied_spans"]
        urls = {src["source_id"]: src["url"] for src in packet["sources"]}
        official = [s for s in spans if "gov.example" in urls.get(s["source_id"], "")]
        text = " ".join(s["quote"] for s in (official or spans))
        has4, has11 = "4 March" in text, "11 March" in text
        verdict = "insufficient_evidence" if has4 == has11 else ("supported" if has4 else "refuted")
        return json.dumps({"verdict": verdict, "explanation": f"decided from {len(official or spans)} span(s)", "evidence_refs": spans, "limitations": []})


def run(script: Script, *, skeptic_on=True, previous=None, cache=None):
    with tempfile.TemporaryDirectory() as tmp:
        return search_evidence.investigate(
            [{"id": "c1", "claim": CLAIM, "human_label": "supported"}],
            search=script.search, getter=html, judge="llm", model="stub", complete=script.complete,
            cache_dir=Path(cache or tmp), allow_openrouter_fallback=False, allow_paid=False, skeptic=skeptic_on, previous=previous)["claims"][0]


class DecideTests(unittest.TestCase):
    P = {"verdict": "supported", "citation_passed": True}

    def test_rules(self) -> None:
        ran = lambda v, c=True: {"status": "ran", "verdict": v, "citation_passed": c}  # noqa: E731
        cases = [
            (self.P, ran("supported"), "S1", "supported", False),
            (self.P, ran("refuted"), "S3", "supported", True),
            (self.P, ran("insufficient_evidence"), "S2", "supported", False),
            (self.P, ran("refuted", False), "S2", "supported", False),  # a refutation whose citation failed is not credible
            (self.P, {"status": "failed"}, "S2", "supported", False),
            (self.P, {"status": "none_found"}, "S2", "supported", False),
            ({"verdict": "insufficient_evidence", "citation_passed": None}, ran("refuted"), "S4", "insufficient_evidence", False),
            ({"verdict": "supported", "citation_passed": False}, ran("refuted"), "S4", "supported", False),
        ]
        for primary, counter, rule, final, conflict in cases:
            out = skeptic.decide(primary, counter)
            self.assertEqual((out["rule"], out["final_verdict"], out["conflict"]), (rule, final, conflict), (primary, counter))

    def test_rescue_policy_is_explicit_and_off_by_default(self) -> None:
        primary = {"verdict": "insufficient_evidence", "citation_passed": None}
        counter = {"status": "ran", "verdict": "refuted", "citation_passed": True}
        self.assertEqual(skeptic.decide(primary, counter)["final_verdict"], "insufficient_evidence")
        rescued = skeptic.decide(primary, counter, rescue=True)
        self.assertEqual((rescued["rule"], rescued["final_verdict"]), ("S5", "refuted"))
        weak = skeptic.decide(primary, {**counter, "citation_passed": False}, rescue=True)
        self.assertEqual(weak["final_verdict"], "insufficient_evidence")


class QueryTests(unittest.TestCase):
    def test_only_the_claim_text_reaches_the_model(self) -> None:
        sent = []
        queries, error = skeptic.generate_queries(CLAIM, lambda s, u: sent.append((s, u)) or '{"adversarial": "Harbor Bridge actual reopening date", "neutral": "Harbor Bridge reopening official record"}')
        self.assertIsNone(error)
        self.assertEqual(len(sent), 1)
        self.assertEqual(json.loads(sent[0][1]), {"claim": CLAIM})
        self.assertEqual([q["kind"] for q in queries], ["adversarial", "neutral"])

    def test_bad_replies_are_failures_not_substitute_queries(self) -> None:
        for reply in ("not json", "{}", '{"adversarial": "x"}', '{"adversarial": 5, "neutral": null}'):
            queries, error = skeptic.generate_queries(CLAIM, lambda s, u, r=reply: r)
            self.assertEqual(queries, [], reply)
            self.assertTrue(error, reply)

    def test_primary_verdict_and_evidence_never_enter_any_counter_prompt(self) -> None:
        script = Script()
        run(script)
        query_calls = [u for s, u in script.prompts if s == QUERY_SYSTEM]
        self.assertEqual(len(query_calls), 1)
        self.assertEqual(json.loads(query_calls[0]), {"claim": CLAIM})
        self.assertNotIn("mayor", query_calls[0])
        self.assertNotIn("supported", query_calls[0])


class ArmTests(unittest.TestCase):
    def test_off_by_default_leaves_no_trace(self) -> None:
        record = run(Script(), skeptic_on=False)
        self.assertNotIn("counter_search", record)
        self.assertNotIn("adjudication", record)
        self.assertEqual(record["verdict"], "supported")

    def test_none_found_is_distinct_from_failed(self) -> None:
        none = run(Script(counter_pages=()))["counter_search"]
        self.assertEqual(none["status"], "none_found")
        bad = run(Script(query_reply="no json here"))["counter_search"]
        self.assertEqual(bad["status"], "failed")
        self.assertIn("usable", bad["reason"])

    def test_counter_search_excludes_pages_the_primary_arm_read(self) -> None:
        script = Script(counter_pages=("https://news.example/a", "https://other.example/b"))
        record = run(script)
        urls = [c["url"] for c in record["counter_search"]["arm"]["candidates"]]
        self.assertNotIn("https://news.example/a", urls)
        self.assertIn("https://other.example/b", urls)

    def test_agreement_keeps_the_verdict_and_records_corroboration(self) -> None:
        record = run(Script(counter_pages=("https://gov.example/c",)))
        self.assertEqual(record["counter_search"]["status"], "ran")
        self.assertEqual(record["adjudication"]["rule"], "S1")
        self.assertEqual(record["verdict"], "supported")
        self.assertEqual(record["adjudication"]["rounds"], [])

    def test_conflict_resolved_in_a_targeted_round(self) -> None:
        script = Script()
        record = run(script)
        adj = record["adjudication"]
        self.assertEqual(adj["rule"], "S3")
        self.assertEqual((adj["state"], adj["final_verdict"], adj["resolution_round"]), ("resolved", "supported", 1))
        self.assertEqual(len(adj["rounds"]), 1)
        self.assertEqual(record["verdict"], "supported")
        self.assertEqual(record["primary_outcome"]["verdict"], "supported")
        self.assertTrue(record["citation_passed"])
        card = check_server.public_view(record)["card"]
        self.assertEqual(card["q4_contradiction"]["status"], "conflict_resolved")
        self.assertTrue(card["q4_contradiction"]["independent_counter_search"])
        self.assertEqual(validate(card, SCHEMA), [])
        urls = {f["url"] for f in record["fetches"]}
        self.assertIn("https://other.example/b", urls, "the conflicting counter page stays on the record")

    def test_unresolved_conflict_abstains_after_at_most_two_rounds(self) -> None:
        script = Script(round_pages=(("https://gov.example/c", "https://gov.example/d"), ("https://gov.example/d",)),
                        judge=lambda packet: json.dumps({"verdict": "insufficient_evidence", "explanation": "both dates appear", "evidence_refs": [], "limitations": []})
                        if len(packet["supplied_spans"]) > 1 else Script._default_judge(packet))
        record = run(script)
        adj = record["adjudication"]
        self.assertEqual((adj["rule"], adj["state"], adj["reason_code"]), ("S3", "unresolved", "unresolved_conflict"))
        self.assertLessEqual(len(adj["rounds"]), skeptic.MAX_ROUNDS)
        self.assertEqual(record["verdict"], "insufficient_evidence")
        self.assertEqual(record["primary_outcome"]["verdict"], "supported")
        assessment = verdicts.assess(record)
        self.assertEqual((assessment["label"], assessment["reason_code"]), ("insufficient_evidence", "unresolved_conflict"))
        card = check_server.public_view(record)["card"]
        self.assertEqual(card["q4_contradiction"]["status"], "conflict_unresolved")
        stances = {i["stance"] for i in card["q4_contradiction"]["items"]}
        self.assertEqual(stances, {"supports", "refutes"}, "both sides of the conflict are shown")
        self.assertEqual(validate(card, SCHEMA), [])

    def test_a_finished_arm_is_not_repeated_on_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = Script(counter_pages=("https://gov.example/c",))
            first = run(script, cache=tmp)
            calls = script.judge_calls
            again = Script()
            second = run(again, previous={"claims": [first]}, cache=tmp)
            self.assertEqual(again.judge_calls, 0)
            self.assertEqual(again.prompts, [])
            self.assertEqual(second["adjudication"], first["adjudication"])
            self.assertGreater(calls, 1)

    def test_an_unavailable_counter_search_is_retried_on_resume_not_kept(self) -> None:
        class Down(Script):
            def search(self, query: str, limit: int):
                if "XCOUNTER" in query:
                    self.queries.append(query)
                    return [], "HTTP 503 from the search provider"
                return super().search(query, limit)

        with tempfile.TemporaryDirectory() as tmp:
            first = run(Down(counter_pages=("https://gov.example/c",)), cache=tmp)
            self.assertEqual(first["counter_search"]["status"], "failed")
            self.assertTrue(skeptic.counter_search_unavailable(first))
            primary = dict(first["primary_outcome"])
            again = Script(counter_pages=("https://gov.example/c",))
            second = run(again, previous={"claims": [first]}, cache=tmp)
            self.assertEqual(second["counter_search"]["status"], "ran")
            self.assertFalse(skeptic.counter_search_unavailable(second))
            self.assertEqual(second["primary_outcome"], primary, "the saved primary judgement is reused, not re-read from the record")
            self.assertEqual(second["adjudication"]["state"], "corroborated")

    def test_card_for_a_failed_counter_search_never_claims_nothing_exists(self) -> None:
        record = run(Script(query_reply="nope"))
        q4 = check_server.public_view(record)["card"]["q4_contradiction"]
        self.assertEqual(q4["status"], "search_failed")
        self.assertFalse(q4["independent_counter_search"])
        self.assertEqual(q4["counter_search"]["status"], "failed")


class HarnessIntegrationTests(unittest.TestCase):
    def test_skeptic_variant_layers_on_a_saved_primary_run_and_reports_extra_cost(self) -> None:
        import eval_hard

        cases = [{"id": "c1", "claim": CLAIM, "gold": "supported", "kind": "supported", "label_strength": "primary-source",
                  "sources": [{"url": "https://gov.example/c"}]}]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            first = Script()
            eval_hard.run_pipeline(cases, name="shipped", out_path=base / "pipeline_shipped.json", search=first.search, getter=html,
                                   complete=first.complete, cache_dir=base / "cache")
            primary_calls = first.judge_calls
            second = Script()
            saved = eval_hard.run_pipeline(cases, name="skeptic", out_path=base / "pipeline_skeptic.json", seed=base / "pipeline_shipped.json",
                                           search=second.search, getter=html, complete=second.complete, cache_dir=base / "cache")
            claim = saved["claims"][0]
            self.assertEqual(claim["primary_outcome"]["verdict"], "supported", "the saved primary judgement was kept, not re-run")
            self.assertGreater(second.judge_calls, 0)
            self.assertEqual(len([q for q in second.queries if "XCOUNTER" in q]) > 0, True)
            self.assertEqual(primary_calls, 1)
            summary = eval_hard.skeptic_summary(saved)
            self.assertEqual(summary["claims_with_arm"], 1)
            self.assertEqual(summary["conflicts"], 1)
            records = eval_hard.pipeline_records(saved, cases)
            self.assertEqual(records[0]["pred"], "supported")
            self.assertEqual(eval_hard.rescue_records(records, saved)[0]["pred"], "supported")

    def test_rescue_records_only_change_claims_with_a_cited_decisive_counter_verdict(self) -> None:
        import eval_hard

        data = {"claims": [{"id": "a", "adjudication": {"rescue_verdict": "refuted"}}, {"id": "b", "adjudication": {"rescue_verdict": None}}]}
        records = [{"id": "a", "gold": "refuted", "pred": "insufficient_evidence", "pred_raw": "insufficient_evidence", "citation_saved_passed": None, "citation_recheck": None},
                   {"id": "b", "gold": "supported", "pred": "insufficient_evidence", "pred_raw": "insufficient_evidence", "citation_saved_passed": None, "citation_recheck": None}]
        out = eval_hard.rescue_records(records, data)
        self.assertEqual([r["pred"] for r in out], ["refuted", "insufficient_evidence"])


if __name__ == "__main__":
    unittest.main()
