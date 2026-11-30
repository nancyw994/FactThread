"""E1 arm B (ADR M1): verdicts rule R11 behind FACTTHREAD_NO_RELEVANT_PASSAGE (default off) and its claim card.

OFFLINE FIXTURES only: no search, fetch or model call.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "tests"))

import check_server  # noqa: E402
import iterative  # noqa: E402
import verdicts  # noqa: E402
from schema_lite import validate  # noqa: E402

SCHEMA = json.loads((ROOT / "config" / "schemas" / "claim_card.v1.json").read_text(encoding="utf-8"))
CLAIM = "The Harbor Board opened a 400 metre pier on March 3, 2031."
A = "https://example.org/a"
B = "https://example.org/b"
C = "https://example.org/c"
R2 = "https://example.org/round2"
ENV = verdicts.NO_PASSAGE_ENV


def no_passage(**over):
    """A finished iterative record: round 1 read pages but no passage qualified; round 2 added nothing."""
    base = {
        "id": "np1", "claim": CLAIM, "search_status": "ok", "fetch_status": "passage_not_found",
        "judge_status": "not_run", "verdict": None, "citation_passed": None, "evidence_found": False,
        "created_at": "2026-11-29T10:00:00+00:00",
        "fetches": [
            {"url": A, "final_url": A, "fetch_status": "ok", "http_status": 200, "passage": None, "fetched_at": "2026-11-29T10:00:05Z"},
            {"url": B, "final_url": B, "fetch_status": "ok", "http_status": 200, "passage": None, "fetched_at": "2026-11-29T10:00:06Z"},
            {"url": C, "final_url": C, "fetch_status": "fetch_failed", "http_status": 403, "error": "HTTP 403", "passage": None},
        ],
        "passages": [], "sources": [], "evidence_refs": [], "limitations": [],
        "retrieval_rounds": {"version": "iterative-1", "rounds_run": 2, "status": "no_relevant_new_passage",
                             "trigger": "no_relevant_passage",
                             "round2": {"status": "no_relevant_new_passage", "new_urls": [R2], "fetched": 1,
                                        "new_passages": 0, "judge_calls": 0}},
    }
    base.update(over)
    return base


def judged(**over):
    quote = "The Harbor Board opened the pier on March 3, 2031."
    base = no_passage(
        fetch_status="ok", judge_status="completed", verdict="supported", citation_passed=True, evidence_found=True,
        validation_status="passed",
        fetches=[{"url": A, "final_url": A, "fetch_status": "ok", "http_status": 200,
                  "passage": {"source_id": "src_a", "url": A, "quote": quote, "start": 0, "end": len(quote)}}],
        sources=[{"source_id": "src_a", "url": A, "title": "a"}],
        passages=[{"source_id": "src_a", "url": A, "quote": quote, "start": 0, "end": len(quote)}],
        evidence_refs=[{"source_id": "src_a", "url": A, "quote": quote, "start": 0, "end": len(quote)}],
        explanation="x", retrieval_rounds={"status": "not_triggered", "rounds_run": 1},
    )
    base.update(over)
    return base


def variants():
    """Records that must keep exactly today's assessment with the flag on (everything except R11 itself)."""
    failed_all = [{"url": A, "fetch_status": "fetch_failed", "http_status": 403}]
    return {
        "source_not_found": no_passage(search_status="source_not_found", fetch_status="not_run", fetches=[]),
        "search_unavailable": no_passage(search_status="search_unavailable", fetch_status="not_run", fetches=[]),
        "every_fetch_failed": no_passage(fetch_status="fetch_failed", fetches=failed_all),
        "validation_failed": judged(judge_status="validation_failed", verdict=None, citation_passed=False,
                                    validation_status="validation_failed"),
        "rate_limited": no_passage(judge_status="rate_limited"),
        "round2_pending": no_passage(retrieval_rounds={"status": "pending", "trigger": "no_relevant_passage", "rounds_run": 1}),
        "round2_not_run": no_passage(retrieval_rounds=None),
        "round2_found_passage_judge_failed": no_passage(retrieval_rounds={
            "status": "judge_failed", "rounds_run": 2,
            "round2": {"status": "judge_failed", "new_passages": 1, "judge_calls": 1, "judge_status": "validation_failed"}}),
        "round2_token_cap": no_passage(retrieval_rounds={"status": "token_cap", "rounds_run": 2,
                                                         "round2": {"status": "token_cap", "new_passages": 1, "judge_calls": 0}}),
        "judged_supported": judged(),
        "judged_insufficient": judged(verdict="insufficient_evidence"),
    }


class FlagTests(unittest.TestCase):
    def test_flag_parsing_follows_recovery_convention_and_defaults_off(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(verdicts.no_passage_enabled())
        for value in ("on", "1", "true", "YES", " On "):
            self.assertTrue(verdicts.no_passage_enabled({ENV: value}), value)
        for value in ("off", "0", "false", "no", "", "maybe"):
            self.assertFalse(verdicts.no_passage_enabled({ENV: value}), value)

    def test_final_round_statuses_are_iterative_final_states(self) -> None:
        self.assertLessEqual(verdicts.NO_PASSAGE_FINAL_ROUNDS, iterative.FINAL)
        self.assertNotIn("pending", verdicts.NO_PASSAGE_FINAL_ROUNDS)
        self.assertNotIn("adopted", verdicts.NO_PASSAGE_FINAL_ROUNDS)


class FlagOffIdentityTests(unittest.TestCase):
    def test_assess_with_flag_unset_off_or_false_is_identical_to_today(self) -> None:
        records = {"no_passage": no_passage(), **variants()}
        for name, rec in records.items():
            with mock.patch.dict(os.environ, {}, clear=True):
                unset = verdicts.assess(copy.deepcopy(rec))
            with mock.patch.dict(os.environ, {ENV: "off"}):
                off = verdicts.assess(copy.deepcopy(rec))
            explicit = verdicts.assess(copy.deepcopy(rec), no_relevant_passage=False)
            self.assertEqual(unset, off, name)
            self.assertEqual(unset, explicit, name)
            self.assertNotEqual(unset["rule"], "R11", name)
        today = verdicts.assess(no_passage(), no_relevant_passage=False)
        self.assertEqual((today["label"], today["rule"], today["workflow_state"], today["reason_code"]),
                         (None, "R0", "not_started", None))

    def test_card_with_flag_off_is_identical_to_unset(self) -> None:
        for rec in (no_passage(), judged()):
            with mock.patch.dict(os.environ, {}, clear=True):
                unset = check_server.public_view(copy.deepcopy(rec))
            with mock.patch.dict(os.environ, {ENV: "off"}):
                off = check_server.public_view(copy.deepcopy(rec))
            self.assertEqual(json.dumps(unset, sort_keys=True, ensure_ascii=False), json.dumps(off, sort_keys=True, ensure_ascii=False))
        card = unset_card = check_server.public_view(no_passage())["card"]
        self.assertEqual(card["q6_rationale"]["note"], "还没有开始核查。")
        self.assertNotIn("outcome", json.dumps(unset_card["q2_evidence"]))


class FlagOnTests(unittest.TestCase):
    def test_pages_read_no_passage_after_final_round_is_insufficient_no_relevant_passage(self) -> None:
        for status in sorted(verdicts.NO_PASSAGE_FINAL_ROUNDS):
            rec = no_passage(retrieval_rounds={"status": status, "rounds_run": 2, "round2": {"new_passages": 0, "judge_calls": 0}})
            out = verdicts.assess(rec, no_relevant_passage=True)
            self.assertEqual((out["label"], out["rule"], out["reason_code"], out["workflow_state"]),
                             ("insufficient_evidence", "R11", "no_relevant_passage", "completed"), status)
            self.assertEqual(out["workflow_zh"], "已完成")
        with mock.patch.dict(os.environ, {ENV: "on"}):
            self.assertEqual(verdicts.assess(no_passage())["rule"], "R11")

    def test_everything_else_keeps_todays_assessment(self) -> None:
        for name, rec in variants().items():
            self.assertEqual(verdicts.assess(copy.deepcopy(rec), no_relevant_passage=True),
                             verdicts.assess(copy.deepcopy(rec), no_relevant_passage=False), name)
        v = variants()
        self.assertEqual(verdicts.assess(v["source_not_found"], no_relevant_passage=True)["rule"], "R8")
        self.assertEqual(verdicts.assess(v["search_unavailable"], no_relevant_passage=True)["rule"], "R9")
        self.assertEqual(verdicts.assess(v["every_fetch_failed"], no_relevant_passage=True)["rule"], "R9")
        vf = verdicts.assess(v["validation_failed"], no_relevant_passage=True)
        self.assertEqual((vf["label"], vf["rule"], vf["workflow_state"]), (None, "R0", "failed"))
        self.assertEqual(verdicts.assess(v["round2_pending"], no_relevant_passage=True)["rule"], "R0")

    def test_active_run_stays_running(self) -> None:
        for active in ("search", "fetch", "judge"):
            out = verdicts.assess(no_passage(), active=active, no_relevant_passage=True)
            self.assertEqual((out["label"], out["rule"], out["workflow_state"]), (None, "R0", "running"), active)

    def test_opinion_is_still_not_verifiable(self) -> None:
        out = verdicts.assess(no_passage(), {"fact_type": "opinion"}, no_relevant_passage=True)
        self.assertEqual((out["label"], out["rule"]), ("not_verifiable", "R1"))

    def test_any_passage_on_record_or_fetch_blocks_r11(self) -> None:
        p = {"source_id": "s", "quote": "q", "start": 0, "end": 1}
        rec = no_passage()
        rec["fetches"][0]["passage"] = p
        self.assertEqual(verdicts.assess(rec, no_relevant_passage=True)["rule"], "R0")
        self.assertEqual(verdicts.assess(no_passage(passages=[p]), no_relevant_passage=True)["rule"], "R0")

    def test_assess_is_pure(self) -> None:
        rec = no_passage()
        before = copy.deepcopy(rec)
        verdicts.assess(rec, no_relevant_passage=True)
        self.assertEqual(rec, before)


class CardTests(unittest.TestCase):
    def card(self, rec):
        with mock.patch.dict(os.environ, {ENV: "on"}):
            return check_server.public_view(copy.deepcopy(rec))["card"]

    def test_card_lists_every_page_with_its_status_and_never_says_not_started(self) -> None:
        card = self.card(no_passage())
        self.assertEqual(validate(card, SCHEMA), [])
        a = card["assessment"]
        self.assertEqual((a["label"], a["reason_code"], a["workflow_state"]), ("insufficient_evidence", "no_relevant_passage", "completed"))
        pages = {p["url"]: p for p in card["q2_evidence"]["pages_read"]}
        self.assertEqual(set(pages), {A, B, C, R2})
        self.assertEqual(pages[A]["outcome"], "read_no_qualifying_passage")
        self.assertEqual(pages[A]["http_status"], 200)
        self.assertEqual(pages[C]["outcome"], "unreadable")
        self.assertIn("HTTP 403", pages[C]["detail"])
        self.assertEqual((pages[R2]["round"], pages[R2]["outcome"]), (2, "round2_no_qualifying_passage"))
        text = json.dumps(card, ensure_ascii=False)
        self.assertNotIn("还没有开始核查", text)
        self.assertNotIn("未开始", text)
        self.assertNotIn("保留第一轮结论", text)
        summary = [i["text"] for i in card["q5_uncertain"] if "符合条件的相关段落" in i["text"]]
        self.assertEqual(len(summary), 1)
        self.assertIn("读取了 2 个页面", summary[0])
        self.assertIn("不表示声明是错的", summary[0])
        self.assertIn("第二轮另检查了 1 个新页面", summary[0])
        self.assertIsNone(card["q6_rationale"]["text"])
        self.assertIn("R11", card["q6_rationale"]["note"])

    def test_round2_unreadable_pages_are_marked_unreadable(self) -> None:
        rec = no_passage(retrieval_rounds={"status": "pages_unreadable", "rounds_run": 2,
                                           "round2": {"status": "pages_unreadable", "new_urls": [R2], "fetched": 1,
                                                      "new_passages": 0, "judge_calls": 0}})
        card = self.card(rec)
        page = [p for p in card["q2_evidence"]["pages_read"] if p["url"] == R2][0]
        self.assertEqual(page["outcome"], "unreadable")
        self.assertTrue(any("第二轮选中的 1 个新页面都未能读取" in i["text"] for i in card["q5_uncertain"]))

    def test_round2_pages_already_in_fetches_are_not_listed_twice(self) -> None:
        rec = no_passage()
        rec["fetches"].append({"url": R2, "final_url": R2, "fetch_status": "ok", "http_status": 200, "passage": None, "round": 2})
        pages = self.card(rec)["q2_evidence"]["pages_read"]
        self.assertEqual([p["url"] for p in pages].count(R2), 1)
        self.assertEqual([p for p in pages if p["url"] == R2][0]["round"], 2)

    def test_other_cards_are_unchanged_with_the_flag_on(self) -> None:
        for name, rec in variants().items():
            with mock.patch.dict(os.environ, {}, clear=True):
                off = check_server.public_view(copy.deepcopy(rec))
            with mock.patch.dict(os.environ, {ENV: "on"}):
                on = check_server.public_view(copy.deepcopy(rec))
            self.assertEqual(json.dumps(off, sort_keys=True, ensure_ascii=False), json.dumps(on, sort_keys=True, ensure_ascii=False), name)


if __name__ == "__main__":
    unittest.main()
