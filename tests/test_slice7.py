"""Slice 7: bounded iterative retrieval and the compound-claim policy. Offline: search, fetch and model are stand-ins."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "web", "tests"):
    sys.path.insert(0, str(ROOT / sub))

import check_server  # noqa: E402
import injection  # noqa: E402
import compound  # noqa: E402
import iterative  # noqa: E402
import search_evidence  # noqa: E402
import verdicts  # noqa: E402
from schema_lite import validate  # noqa: E402

SCHEMA = json.loads((ROOT / "config" / "schemas" / "claim_card.v1.json").read_text(encoding="utf-8"))
CLAIM = "The Harbor Bridge reopened to traffic on 4 March 2025 after repairs on the main span."
PAGES = {
    "https://news.example/a": "The Harbor Bridge reopened to traffic after repairs on the main span, the mayor said at a press event.",
    "https://gov.example/c": "Official record: the Harbor Bridge reopened to traffic on 4 March 2025 after repairs on the main span were signed off.",
    "https://gov.example/d": "Official record: the Harbor Bridge reopened to traffic on 11 March 2025 after repairs on the main span were signed off.",
}


def html(url: str) -> dict:
    body = PAGES.get(url)
    if body is None:
        return {"http_status": 404, "final_url": url, "raw": "", "truncated": False, "error": "HTTP 404"}
    return {"http_status": 200, "final_url": url, "raw": f"<html><title>t</title><body><p>{body}</p></body></html>", "truncated": False, "error": None}


class Script:
    """Round 1 searches return the vague news page; searches after the first judge call return ``round2``."""

    def __init__(self, round2=("https://gov.example/c",), judge=None, round2_error=None):
        self.round2, self.round2_error = round2, round2_error
        self.judged = False
        self.queries: list[str] = []
        self.round2_queries: list[str] = []
        self.judge_calls = 0
        self.judge = judge or self._default

    def search(self, query: str, limit: int):
        self.queries.append(query)
        if not self.judged:
            return [{"url": "https://news.example/a", "title": "t", "quote": "s"}], None
        self.round2_queries.append(query)
        if self.round2_error:
            return [], self.round2_error
        return [{"url": u, "title": "t", "quote": "s"} for u in ("https://news.example/a",) + tuple(self.round2)], None

    def complete(self, system: str, user: str) -> str:
        self.judged = True
        self.judge_calls += 1
        packet = injection.packet_from_user(user)
        return self.judge(packet)

    @staticmethod
    def _default(packet: dict) -> str:
        spans = packet["supplied_spans"]
        text = " ".join(s["quote"] for s in spans)
        verdict = "supported" if "4 March 2025" in text else "refuted" if "11 March 2025" in text else "insufficient_evidence"
        return json.dumps({"verdict": verdict, "explanation": f"from {len(spans)} span(s)", "evidence_refs": spans, "limitations": []})


def run(script: Script, *, on=True, compound_on=False, previous=None, cache=None, claim=CLAIM):
    with tempfile.TemporaryDirectory() as tmp:
        return search_evidence.investigate(
            [{"id": "c1", "claim": claim, "human_label": "supported"}],
            search=script.search, getter=html, judge="llm", model="stub", complete=script.complete,
            cache_dir=Path(cache or tmp), allow_openrouter_fallback=False, allow_paid=False, previous=previous,
            iterative=on, compound_policy=compound_on)["claims"][0]


class TriggerTests(unittest.TestCase):
    def test_only_evidence_gaps_trigger_a_second_round(self) -> None:
        base = {"search_status": "ok", "judge_status": "completed", "citation_passed": True}
        self.assertEqual(iterative.trigger({**base, "verdict": "insufficient_evidence"}), "judged_insufficient")
        self.assertIsNone(iterative.trigger({**base, "verdict": "supported"}))
        self.assertIsNone(iterative.trigger({**base, "verdict": "refuted"}))
        self.assertIsNone(iterative.trigger({**base, "verdict": "insufficient_evidence", "citation_passed": False}))
        self.assertEqual(iterative.trigger({**base, "verdict": "insufficient_evidence", "compound": {"rule": "part_uncovered"}}), "part_uncovered")
        self.assertEqual(iterative.trigger({"search_status": "ok", "judge_status": "not_run", "fetch_status": "passage_not_found"}), "no_relevant_passage")
        self.assertEqual(iterative.trigger({"search_status": "source_not_found", "judge_status": "not_run"}), "no_source_found")
        for state in ({"judge_status": "rate_limited", "search_status": "ok"}, {"judge_status": "validation_failed", "search_status": "ok"},
                      {"judge_status": "not_run", "search_status": "search_unavailable"}):
            self.assertIsNone(iterative.trigger(state), state)

    def test_flag_defaults(self) -> None:
        self.assertTrue(iterative.enabled({}), "default-on after the pre-registered hard-set evaluation")
        self.assertFalse(iterative.enabled({iterative.ENV: "off"}))
        self.assertFalse(compound.enabled({}), "compound policy failed its criterion; stays off")
        self.assertTrue(compound.enabled({compound.ENV: "on"}))

    def test_queries_target_anchors_missing_from_round_one_and_differ_from_it(self) -> None:
        record = {"claim": CLAIM, "queries": [{"query": q} for q in search_evidence.build_queries(CLAIM)]}
        texts = [PAGES["https://news.example/a"]]
        self.assertEqual(iterative.missing_anchors(CLAIM, texts), ["4", "March", "2025"])
        queries = iterative.round_queries(record, texts)
        self.assertLessEqual(len(queries), iterative.MAX_QUERIES)
        self.assertIn("4 March 2025", queries[0])
        self.assertTrue(all(q.lower() not in {r["query"].lower() for r in record["queries"]} for q in queries))


class RoundTests(unittest.TestCase):
    def test_off_leaves_no_trace_and_one_judge_call(self) -> None:
        script = Script()
        record = run(script, on=False)
        self.assertEqual(record["verdict"], "insufficient_evidence")
        self.assertNotIn("retrieval_rounds", record)
        self.assertEqual(script.judge_calls, 1)

    def test_second_round_finds_new_page_and_adopts_audited_judgement(self) -> None:
        script = Script()
        record = run(script)
        rounds = record["retrieval_rounds"]
        self.assertEqual((rounds["status"], rounds["trigger"], rounds["rounds_run"]), ("adopted", "judged_insufficient", 2))
        self.assertEqual(rounds["round1"]["verdict"], "insufficient_evidence")
        self.assertEqual(record["verdict"], "supported")
        self.assertTrue(record["citation_passed"])
        self.assertEqual(rounds["round2"]["new_urls"], ["https://gov.example/c"], "pages read in round 1 are excluded")
        self.assertEqual(script.judge_calls, 2)
        self.assertLessEqual(len(script.round2_queries), iterative.MAX_QUERIES)
        self.assertEqual(verdicts.assess(record)["label"], "supported")
        card = check_server.public_view(record)["card"]
        self.assertEqual(validate(card, SCHEMA), [])
        self.assertEqual(card["retrieval"]["status"], "adopted")
        self.assertTrue(any("第二轮检索找到了新证据" in i["text"] for i in card["q5_uncertain"]))

    def test_decisive_round_one_runs_no_second_round(self) -> None:
        PAGES["https://news.example/a2"] = PAGES["https://gov.example/c"]
        try:
            script = Script()
            script.search = lambda q, n: ([{"url": "https://news.example/a2", "title": "t", "quote": "s"}], None)
            record = run(script)
        finally:
            PAGES.pop("https://news.example/a2")
        self.assertEqual(record["verdict"], "supported")
        self.assertEqual(record["retrieval_rounds"]["status"], "not_triggered")
        self.assertEqual(script.judge_calls, 1)

    def test_no_new_pages_keeps_round_one_without_a_judge_call(self) -> None:
        script = Script(round2=())
        record = run(script)
        self.assertEqual(record["retrieval_rounds"]["status"], "no_new_pages")
        self.assertEqual(record["verdict"], "insufficient_evidence")
        self.assertEqual(script.judge_calls, 1)

    def test_round_two_citation_failure_keeps_round_one(self) -> None:
        def bad(packet: dict) -> str:
            spans = packet["supplied_spans"]
            if any("4 March 2025" in s["quote"] for s in spans):
                ref = dict(spans[-1], quote=spans[-1]["quote"].replace("4 March", "5 March"))
                return json.dumps({"verdict": "supported", "explanation": "x", "evidence_refs": [ref], "limitations": []})
            return Script._default(packet)

        record = run(Script(judge=bad))
        self.assertEqual(record["retrieval_rounds"]["status"], "judge_failed")
        self.assertEqual(record["verdict"], "insufficient_evidence")
        self.assertTrue(record["citation_passed"])

    def test_token_cap_stops_before_the_judge_call(self) -> None:
        old = iterative.TOKEN_CAP
        iterative.TOKEN_CAP = 10
        try:
            script = Script()
            record = run(script)
        finally:
            iterative.TOKEN_CAP = old
        self.assertEqual(record["retrieval_rounds"]["status"], "token_cap")
        self.assertEqual(script.judge_calls, 1)
        self.assertEqual(record["verdict"], "insufficient_evidence")

    def test_unavailable_round_two_search_is_pending_then_resumed_once(self) -> None:
        with tempfile.TemporaryDirectory() as cache:
            first = Script(round2_error="search_unavailable: down")
            record = run(first, cache=cache)
            self.assertEqual(record["retrieval_rounds"]["status"], "pending")
            self.assertEqual(record["verdict"], "insufficient_evidence")
            second = Script()
            second.judged = True
            resumed = run(second, cache=cache, previous={"claims": [record]})
            self.assertEqual(resumed["retrieval_rounds"]["status"], "adopted")
            third = Script()
            third.judged = True
            again = run(third, cache=cache, previous={"claims": [resumed]})
            self.assertEqual(third.judge_calls, 0, "a finished round is never re-run")
            self.assertEqual(again["verdict"], "supported")


class CompoundTests(unittest.TestCase):
    TWO = "Spain beat Argentina 1-0 in the final in Madrid, with Ferran Torres scoring in the 96th minute."

    def test_splitter_is_conservative(self) -> None:
        self.assertEqual(len(compound.parts(self.TWO)), 2)
        self.assertEqual(len(compound.parts(CLAIM)), 1)
        self.assertEqual(len(compound.parts("Apples, pears and plums are fruit.")), 1)

    def _record(self, quote: str, verdict: str = "supported") -> dict:
        return {"id": "k", "claim": self.TWO, "judge_status": "completed", "verdict": verdict, "citation_passed": True,
                "evidence_refs": [{"quote": quote}], "limitations": []}

    def test_uncovered_part_withholds_supported(self) -> None:
        record = self._record("Spain beat Argentina 1-0 in the final played in Madrid on Sunday.")
        block = compound.apply(record)
        self.assertEqual(block["rule"], "part_uncovered")
        self.assertEqual(record["verdict"], "insufficient_evidence")
        self.assertEqual([p["covered"] for p in block["parts"]], [True, False])
        self.assertEqual(verdicts.insufficient_reason(record), "compound_part_uncovered")
        self.assertEqual(compound.apply(record)["judge_verdict"], "supported", "idempotent")

    def test_every_part_covered_keeps_supported_and_refuted_stays_refuted(self) -> None:
        both = "Spain beat Argentina 1-0 in the final in Madrid; Ferran Torres scored in the 96th minute."
        self.assertEqual(compound.apply(r := self._record(both))["rule"], "all_parts_covered")
        self.assertEqual(r["verdict"], "supported")
        self.assertEqual(compound.apply(r := self._record("Spain beat Argentina 1-0.", "refuted"))["rule"], "a_part_refuted")
        self.assertEqual(r["verdict"], "refuted")

    def test_partially_supported_is_never_produced(self) -> None:
        record = self._record("Spain beat Argentina 1-0 in the final in Madrid.")
        compound.apply(record)
        self.assertNotEqual(record["verdict"], "partially_supported")


class HarnessTests(unittest.TestCase):
    def test_iterative_variant_layers_on_saved_shipped_run(self) -> None:
        import eval_hard

        cases = [{"id": "c1", "claim": CLAIM, "gold": "supported", "kind": "supported", "label_strength": "primary-source",
                  "sources": [{"url": "https://gov.example/c"}]}]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            first = Script(round2=())
            eval_hard.run_pipeline(cases, name="shipped", out_path=base / "pipeline_shipped.json", search=first.search, getter=html,
                                   complete=first.complete, cache_dir=base / "cache")
            second = Script()
            second.judged = True
            saved = eval_hard.run_pipeline(cases, name="iterative", out_path=base / "pipeline_iterative.json",
                                           seed=base / "pipeline_shipped.json", search=second.search, getter=html,
                                           complete=second.complete, cache_dir=base / "cache")
            self.assertEqual(second.judge_calls, 1, "round 1 judgement was kept; only round 2 called the model")
            summary = eval_hard.iterative_summary(saved)
            self.assertEqual((summary["triggered"], summary["verdict_changed"]), (1, ["c1"]))
            records = eval_hard.pipeline_records(saved, cases)
            self.assertEqual(records[0]["pred"], "supported")
            _, comp = eval_hard.compound_data(saved)
            self.assertEqual(comp["compound_claims"], 0)


if __name__ == "__main__":
    unittest.main()
