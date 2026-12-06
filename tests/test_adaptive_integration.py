"""FACTTHREAD_ADAPTIVE_READING production integration (Nancy 2026-11-30): one flag, default off, switches the D6k
adaptive packet AND the Evidence-ID citation protocol together. Offline: search, fetch and model are fakes.

* Flag off: every scenario in ``adaptive_scenarios`` (records, public views, claim cards and the exact prompts the
  model saw) equals ``fixtures/adaptive_flag_off_golden.json``, which was produced by running the same harness on a
  ``git archive`` of HEAD 1141e71 (code before the integration).
* Flag on: D6k packet, Evidence-ID refs that are exact page slices, repair budget 1, audit L1/L2, claim card,
  input-article downgrade, iterative round 2, rate limit, article and chat paths.
* No configuration pairs the adaptive packet with legacy citations (pilot arm B, STOP) or Evidence-ID with the
  shipped packet.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "web", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import acquire_url  # noqa: E402
import adaptive_reading  # noqa: E402
import adaptive_scenarios as sc  # noqa: E402
import check_server  # noqa: E402
import evidence_ids  # noqa: E402
import judge_evidence  # noqa: E402
import search_evidence  # noqa: E402
import verdicts  # noqa: E402
from schema_lite import validate  # noqa: E402

GOLDEN = ROOT / "tests" / "fixtures" / "adaptive_flag_off_golden.json"
SCHEMA = json.loads((ROOT / "config" / "schemas" / "claim_card.v1.json").read_text(encoding="utf-8"))
FLAG = "FACTTHREAD_ADAPTIVE_READING"


def _env(value: str | None) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in {FLAG, "FACTTHREAD_ARTICLE_MAX_COMPLETION_TOKENS"}}
    if value is not None:
        env[FLAG] = value
    return env


def _run(value: str | None) -> dict:
    with patch.dict(os.environ, _env(value), clear=True):
        return json.loads(json.dumps(sc.run_all(), ensure_ascii=False, sort_keys=True))


# Phase 1 remediation (Nancy 2026-12-02, P1 final assessment / request accounting): the iterative record now carries
# the ADOPTED round's limitations, keeps round 1's limitations/attribution/content/document scope in its history, and
# accounts the round-2 judge request. These are the only intentional differences from the HEAD golden (which is kept
# unchanged); public views, claim cards and every prompt the model saw must still match it exactly.
ITERATIVE_SCENARIOS = ("iterative_round2_supported", "iterative_round2_refuted")
ROUND1_HISTORY_KEYS = ("attribution_check", "content_check", "document_scope", "limitations")


def _without_remediation_deltas(doc: dict) -> dict:
    doc = json.loads(json.dumps(doc, ensure_ascii=False))
    for name in ITERATIVE_SCENARIOS:
        record = doc[name]["record"]
        record["judge_requests"] = record["judge_requests"][:1]
        for key in ("request_attempts", "successful_calls"):
            record["call_usage"].pop(key, None)
        record.pop("limitations", None)
        for key in ROUND1_HISTORY_KEYS:
            record["retrieval_rounds"]["round1"].pop(key, None)
    return doc


class FlagOffIsByteIdentical(unittest.TestCase):
    def test_flag_unset_matches_head_golden_including_prompts(self) -> None:
        golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
        self.assertEqual(_without_remediation_deltas(_run(None)), _without_remediation_deltas(golden))

    def test_explicit_off_values_match_the_golden_too(self) -> None:
        golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
        for value in ("off", "0", ""):
            with self.subTest(value=value):
                self.assertEqual(_without_remediation_deltas(_run(value)), _without_remediation_deltas(golden))

    def test_the_only_differences_are_the_intentional_remediation_ones(self) -> None:
        golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
        now = _run(None)
        for name in set(golden) - set(ITERATIVE_SCENARIOS):
            self.assertEqual(now[name], golden[name], name)
        for name in ITERATIVE_SCENARIOS:
            with self.subTest(scenario=name):
                old, new = golden[name]["record"], now[name]["record"]
                for key in set(old) | set(new):
                    if key not in {"judge_requests", "call_usage", "limitations", "retrieval_rounds"}:
                        self.assertEqual(new.get(key), old.get(key), key)
                self.assertEqual({k: v for k, v in now[name].items() if k != "record"},
                                 {k: v for k, v in golden[name].items() if k != "record"})
                # round 1 request unchanged; round 2 request appended and labelled
                self.assertEqual(new["judge_requests"][0], old["judge_requests"][0])
                self.assertEqual(len(new["judge_requests"]), 2)
                self.assertEqual(new["judge_requests"][1].get("round"), 2)
                self.assertEqual(new["call_usage"]["request_attempts"], old["call_usage"]["request_attempts"] + 1)
                # limitations describe the adopted (round 2) evidence; round 1's are kept in history
                round1 = new["retrieval_rounds"]["round1"]
                self.assertEqual(round1["limitations"], old["limitations"])
                self.assertNotEqual(new["limitations"], old["limitations"])
                old_rounds = old["retrieval_rounds"]
                stripped = {**new["retrieval_rounds"], "round1": {k: v for k, v in round1.items() if k not in ROUND1_HISTORY_KEYS}}
                self.assertEqual(stripped, old_rounds)

    def test_golden_covers_every_entry_point_and_never_saw_evidence_ids(self) -> None:
        golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
        self.assertEqual(set(golden), {"iterative_round2_supported", "iterative_round2_refuted", "single_pass", "long_page",
                                       "repair_then_ok", "citation_fabricated", "rate_limited", "input_article_only",
                                       "check_job", "chat", "article"})
        text = json.dumps(golden)
        self.assertIsNone(re.search(r"ev_[0-9a-f]{16}", text))
        self.assertNotIn('"citation_protocol"', text)
        self.assertNotIn("adaptive-reading", text)

    def test_flag_off_does_not_import_the_experiment_modules(self) -> None:
        import subprocess

        code = ("import sys; sys.path[:0]=['pipeline','web','tests']; import adaptive_scenarios as sc; sc.run_all(); "
                "print(sorted(m for m in ('adaptive_reading','evidence_ids','document_reading','citation_hygiene',"
                "'citation_quality') if m in sys.modules))")
        out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=_env(None), capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        self.assertEqual(out.stdout.strip().splitlines()[-1], "[]")


class OneFlagBothChanges(unittest.TestCase):
    def test_names_match_the_experiment_module(self) -> None:
        self.assertEqual(search_evidence.ADAPTIVE_ENV, adaptive_reading.ENV)
        self.assertEqual(acquire_url.ADAPTIVE_PACKET, adaptive_reading.VERSION)

    def test_product_is_d6k_with_every_value_explicit(self) -> None:
        # D6k (pilot arm C) + P1 citation hygiene (Nancy 2026-11-30); hygiene is the only addition.
        self.assertEqual(adaptive_reading.PRODUCT, {"mode": "complementary", "full_short": True, "short_page_chars": 6000,
                                                    "k": 3, "global_chars": 12000, "token_budget": 9000, "hygiene": True})
        seen = {}
        with patch.object(adaptive_reading, "build_packet", lambda claim, pages, **kw: seen.update(kw) or {"pieces": []}):
            self.assertIsNone(adaptive_reading.packet_if_enabled("c", [], env={}))
            adaptive_reading.packet_if_enabled("c", [], env={FLAG: "on"})
        self.assertEqual(seen, adaptive_reading.PRODUCT)

    def _captured_protocol(self, value: str | None) -> list[dict]:
        seen: list[dict] = []
        real = acquire_url.judge_acquired

        def spy(acquired, **kwargs):
            seen.append({"protocol": kwargs.get("citation_protocol", "<absent>"),
                         "packet": [row.get("evidence_packet") for row in acquired["claims"]]})
            return real(acquired, **kwargs)

        with patch.dict(os.environ, _env(value), clear=True), patch.object(acquire_url, "judge_acquired", spy):
            sc._investigate("spy", first=("https://gov.example/c",), iterative=True)
        return seen

    def test_flag_on_always_sends_the_adaptive_packet_with_evidence_ids(self) -> None:
        seen = self._captured_protocol("on")
        self.assertTrue(seen)
        self.assertTrue(all(s == {"protocol": "evidence_id", "packet": ["adaptive-reading-1"]} for s in seen), seen)

    def test_flag_off_passes_no_protocol_argument_at_all(self) -> None:
        seen = self._captured_protocol(None)
        self.assertTrue(seen)
        self.assertTrue(all(s == {"protocol": "<absent>", "packet": [None]} for s in seen), seen)


class NoArmBConfiguration(unittest.TestCase):
    """Adaptive packet + legacy citations (arm B, STOP) and Evidence-ID + shipped packet are refused before any call."""

    def _acquired(self, packet: str | None) -> dict:
        row = {"id": "c1", "claim": "x", "status": "ready", "source": {"source_id": "s", "url": "u"},
               "passages": [{"source_id": "s", "quote": "q", "start": 0, "end": 1}]}
        if packet:
            row["evidence_packet"] = packet
        return {"claims": [row], "pages": [{"source_id": "s", "body": "q", "content_sha256": "h", "final_url": "u"}]}

    def _refused(self, packet: str | None, protocol: str) -> None:
        calls = []
        with self.assertRaises(ValueError):
            acquire_url.judge_acquired(self._acquired(packet), judge="llm", model="stub",
                                       complete=lambda s, u: calls.append(1) or "{}", citation_protocol=protocol)
        self.assertEqual(calls, [])

    def test_adaptive_packet_with_shipped_citations_is_refused(self) -> None:
        self._refused("adaptive-reading-1", "shipped")

    def test_shipped_packet_with_evidence_ids_is_refused(self) -> None:
        self._refused(None, "evidence_id")

    def test_unknown_protocol_is_refused(self) -> None:
        self._refused("adaptive-reading-1", "legacy")
        self._refused(None, "")

    def test_judge_with_ids_has_exactly_one_production_call_site(self) -> None:
        hits = []
        for path in sorted((ROOT / "pipeline").glob("*.py")) + sorted((ROOT / "web").glob("*.py")):
            if path.name.startswith("eval_") or path.name in ("evidence_ids.py", "evidence_reasoning.py", "integrated_verification.py", "integrated_verification_candidate.py"):  # evidence_reasoning: experimental, flag off, imported by no shipped module (tests/test_evidence_reasoning.py)
                # integrated_verification: experimental (FACTTHREAD_INTEGRATED_VERIFICATION, default off), imported by no shipped module (tests/test_integrated_verification.py)
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if "evidence_ids.judge_with_ids(" in line:
                    hits.append(f"{path.name}:{line.strip()[:60]}")
        self.assertEqual(len(hits), 1, hits)
        self.assertTrue(hits[0].startswith("acquire_url.py:"), hits)

    def test_only_one_flag_exists(self) -> None:
        names = set()
        for path in sorted((ROOT / "pipeline").glob("*.py")) + sorted((ROOT / "web").glob("*.py")):
            names |= set(re.findall(r"FACTTHREAD_[A-Z_]*(?:EVIDENCE_ID|ADAPTIVE)[A-Z_]*", path.read_text(encoding="utf-8")))
        self.assertEqual(names, {FLAG})


class FlagOnCooperation(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.on = _run("on")

    def _record(self, name: str) -> dict:
        return self.on[name]["record"]

    def test_every_prompt_is_an_evidence_id_packet_with_the_prompt_delta(self) -> None:
        for name, out in self.on.items():
            judge_prompts = [p for p in out["prompts"] if "skeptic" not in p[0]]
            self.assertTrue(judge_prompts, name)
            for system, user in judge_prompts:
                for _old, new in evidence_ids.PROMPT_DELTA:
                    self.assertIn(new, system, name)
                packet = sc.injection.packet_from_user(user)
                self.assertIn("evidence", packet, name)
                self.assertNotIn("supplied_spans", packet, name)
                self.assertNotIn("human_label", user)

    def test_refs_are_exact_page_slices_carrying_evidence_ids(self) -> None:
        for name in ("single_pass", "long_page", "repair_then_ok", "iterative_round2_supported", "iterative_round2_refuted"):
            record = self._record(name)
            self.assertEqual(record["judge_status"], "completed", name)
            self.assertTrue(record["citation_passed"], name)
            self.assertEqual(record["reading"]["config"], adaptive_reading.PRODUCT)
            self.assertEqual(record["reading"]["citation_protocol"], "evidence_id")
            for ref in record["evidence_refs"]:
                self.assertRegex(ref["evidence_id"], r"^ev_[0-9a-f]{16}$")
                self.assertEqual(sc.PAGES[ref["url"]][ref["start"]:ref["end"]], ref["quote"], name)

    def test_verdicts_follow_the_evidence(self) -> None:
        self.assertEqual(self._record("iterative_round2_supported")["verdict"], "supported")
        self.assertEqual(self._record("iterative_round2_refuted")["verdict"], "refuted")
        self.assertEqual(self._record("long_page")["verdict"], "supported")

    def test_long_page_is_read_and_failed_fetches_are_skipped(self) -> None:
        record = self._record("long_page")
        self.assertGreater(len(sc.PAGES["https://blog.example/long"]), adaptive_reading.PRODUCT["short_page_chars"])
        self.assertEqual(record["reading"]["pages_read"], 1)  # the 404 page has no readable body
        self.assertLessEqual(record["reading"]["evidence_chars"], 12000)
        self.assertLessEqual(record["reading"]["estimated_tokens"], 9000)
        self.assertNotIn("text", json.dumps(record["reading"]).replace("estimated_tokens", ""))

    def test_repair_budget_is_unchanged(self) -> None:
        self.assertEqual(judge_evidence.MAX_REPAIRS, 1)
        self.assertEqual(len(self.on["repair_then_ok"]["prompts"]), 2)
        self.assertEqual(len(self._record("repair_then_ok")["judge_requests"]), 2)
        bad = self._record("citation_fabricated")
        self.assertEqual(len(self.on["citation_fabricated"]["prompts"]), 1 + judge_evidence.MAX_REPAIRS)
        self.assertEqual(bad["judge_status"], "validation_failed")
        self.assertIsNone(bad.get("verdict"))
        self.assertIsNone(self.on["citation_fabricated"]["view"]["verdict"])

    def test_audit_l1_l2_run_on_evidence_id_refs(self) -> None:
        view = self.on["single_pass"]["view"]["assessment"]
        self.assertEqual(view["audit_l1"]["status"], "passed")
        self.assertEqual(view["audit_l2"]["status"], "passed")
        self.assertEqual(view["label"], "supported")

    def test_l1_still_withholds_a_tampered_evidence_id_ref(self) -> None:
        with patch.dict(os.environ, _env("on"), clear=True), tempfile.TemporaryDirectory() as tmp:
            model = sc.Model()
            out = search_evidence.investigate(
                [{"id": "c1", "claim": sc.CLAIM}], search=sc.Search(model, ("https://gov.example/c",)), getter=sc.html,
                judge="llm", model="stub", complete=model, cache_dir=Path(tmp), allow_openrouter_fallback=False,
                allow_paid=False, iterative=False, compound_policy=False)
            record = out["claims"][0]
            self.assertEqual(verdicts.assess(record)["label"], "supported")
            record["evidence_refs"][0]["quote"] = "The bridge was never closed."
            tampered = verdicts.assess(record)
        self.assertEqual(tampered["audit_l1"]["status"], "failed")
        self.assertEqual((tampered["rule"], tampered["label"]), ("R2", "insufficient_evidence"))  # shipped R2 rule

    def test_claim_card_fields_are_populated(self) -> None:
        for name in ("single_pass", "iterative_round2_supported", "input_article_only"):
            with patch.dict(os.environ, _env("on"), clear=True), tempfile.TemporaryDirectory() as tmp:
                model = sc.Model()
                first = ("https://gov.example/c",) if name != "iterative_round2_supported" else ("https://news.example/a",)
                record = search_evidence.investigate(
                    [{"id": "c1", "claim": sc.CLAIM}], search=sc.Search(model, first), getter=sc.html, judge="llm",
                    model="stub", complete=model, cache_dir=Path(tmp), allow_openrouter_fallback=False, allow_paid=False,
                    iterative=name.startswith("iterative"), compound_policy=False,
                    input_source_url="https://gov.example/c" if name == "input_article_only" else None)["claims"][0]
                card = check_server.public_view(record)["card"]
            self.assertEqual(validate(card, SCHEMA), [], name)

    def test_input_article_only_support_is_still_downgraded(self) -> None:
        record = self._record("input_article_only")
        self.assertEqual(record["verdict"], "insufficient_evidence")
        self.assertFalse(record["evidence_refs"][0]["independent"])

    def test_round_two_judges_the_new_page_with_the_adaptive_packet(self) -> None:
        out = self.on["iterative_round2_supported"]
        self.assertEqual(len(out["prompts"]), 2)
        second = sc.injection.packet_from_user(out["prompts"][1][1])
        self.assertTrue(any("4 March 2025" in piece["text"] for piece in second["evidence"]))
        self.assertEqual(out["view"]["card"]["retrieval"]["status"], "adopted")
        self.assertGreater(len(out["queries"]), 1)

    def test_rate_limit_keeps_the_existing_path(self) -> None:
        record = self._record("rate_limited")
        self.assertEqual(record["judge_status"], "rate_limited")
        self.assertIsNone(record.get("verdict"))
        self.assertEqual(self.on["rate_limited"]["record"]["judge_status"],
                         json.loads(GOLDEN.read_text(encoding="utf-8"))["rate_limited"]["record"]["judge_status"])

    def test_check_job_chat_and_article_use_the_same_integration(self) -> None:
        for name in ("check_job", "chat"):
            view = self.on[name]["view"]
            self.assertEqual(view["verdict"], "supported", name)
            self.assertTrue(view["citations"] and view["citations"][0]["url"].startswith("https://gov.example/"), name)
        article = self.on["article"]
        self.assertEqual(article["status"], "done")
        self.assertTrue(article["prompts"])

    def test_needs_judge_reads_fetched_pages_only_when_on(self) -> None:
        record = {"evidence_found": False, "fetches": [{"fetch_status": "ok"}]}
        with patch.dict(os.environ, _env(None), clear=True):
            self.assertFalse(search_evidence._needs_judge(record, "llm"))
        with patch.dict(os.environ, _env("on"), clear=True):
            self.assertTrue(search_evidence._needs_judge(record, "llm"))
            self.assertFalse(search_evidence._needs_judge(record, "none"))
            self.assertFalse(search_evidence._needs_judge({"evidence_found": False, "fetches": [{"fetch_status": "http_error"}]}, "llm"))

    def test_skeptic_mode_inherits_the_integration(self) -> None:
        with patch.dict(os.environ, _env("on"), clear=True), tempfile.TemporaryDirectory() as tmp:
            model = sc.Model()
            record = search_evidence.investigate(
                [{"id": "c1", "claim": sc.CLAIM}], search=sc.Search(model, ("https://gov.example/c",), ("https://gov.example/c",)),
                getter=sc.html, judge="llm", model="stub", complete=model, cache_dir=Path(tmp),
                allow_openrouter_fallback=False, allow_paid=False, iterative=True, skeptic=True, compound_policy=False)["claims"][0]
        self.assertEqual(record["verdict"], "supported")
        judge_prompts = [p for p in model.prompts if "skeptic" not in p[0]]
        self.assertTrue(all("evidence" in sc.injection.packet_from_user(u) for _, u in judge_prompts))


if __name__ == "__main__":
    unittest.main()
