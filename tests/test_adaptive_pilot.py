"""Adaptive reading live judge pilot runner (scripts/adaptive_pilot.py). OFFLINE: every model call is a fake client.

Invented names; temp cache folders; no search, fetch or model call.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "scripts"))

import adaptive_pilot as ap  # noqa: E402
import judge_evidence  # noqa: E402
import search_evidence  # noqa: E402
__import__("sys").path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))  # tests/ helpers
import private_data  # noqa: E402  (tests/: private-only data rule)

CLAIM = "The Varnholt Prize in Geology, worth 48,000 kronor, was awarded to Mira Selt in 2031 for mapping the Ostrava Rift."
P_GOOD = "In 2031 Mira Selt received the Varnholt Prize in Geology for her mapping of the Ostrava Rift."
P_PRIZE = "The Varnholt Prize in Geology now carries 52,000 kronor; Mira Selt accepted it in Brno on 14 March 2031."
FILLER = "Survey notes describe faults, basins and sediment cores in the eastern hills in plain detail for visitors."
URL = "https://example.org/varnholt"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def long_body() -> str:
    parts = [f"Part {i}. {FILLER}" for i in range(90)]
    parts[5], parts[70] = P_GOOD, P_PRIZE
    return "\n\n".join(parts) + "\n"


BODY = long_body()
SID = "src_" + sha(URL)[:12]


def page() -> dict:
    return {"source_id": SID, "original_url": URL, "final_url": URL, "body": BODY, "content_sha256": sha(BODY),
            "fetch_status": "ok", "truncated": False, "is_complete": False, "completeness": "unconfirmed", "title": "T",
            "fetched_at": datetime.now(timezone.utc).isoformat(), "http_status": 200}


def record() -> dict:
    return {"id": "fx1", "_set": "vx", "claim": CLAIM, "human_label": "refuted", "search_status": "ok", "fetch_status": "ok",
            "fetches": [{"url": URL, "final_url": URL, "fetch_status": "ok", "content_sha256": sha(BODY), "passage": {"x": 1}}],
            "selected": [{"url": URL, "title": "T"}], "candidates": [], "limitations": []}


class FakeLLM:
    """Stands in for judge_evidence._live_complete: records calls and fills the meter like the live client."""

    def __init__(self, replies, provider="cerebras", model="gpt-oss-120b", error=None):
        self.replies, self.provider, self.model, self.error = list(replies), provider, model, error
        self.calls = []

    def factory(self, meter):
        def complete(system, user):
            self.calls.append((system, user))
            if self.error:
                raise self.error
            reply = self.replies.pop(0) if self.replies else "{}"
            reply = reply(user) if callable(reply) else reply
            meter.add({"content": reply, "provider": self.provider, "requested_model": self.model, "model": self.model,
                       "route_reason": "cerebras_primary", "usage": {"prompt_tokens": 100, "completion_tokens": 20},
                       "attempts": [{"provider": self.provider, "model": self.model, "ok": True}], "elapsed_s": 0.1,
                       "cost_usd": "unknown", "rate_limit_headers": {}, "finish_reason": "stop"})
            return reply
        return complete


def shipped_reply(user: str, verdict: str = "refuted", tamper: bool = False) -> str:
    packet = json.loads(user[user.index("{"): user.rindex("}") + 1]) if "{" in user else {}
    spans = _find(packet, "supplied_spans") or []
    span = next((s for s in spans if "52,000" in s["quote"]), spans[0])
    ref = {k: span[k] for k in ("source_id", "quote", "start", "end")}
    if tamper:
        ref["start"] += 1
    return json.dumps({"verdict": verdict, "attribution_check": "not_applicable", "content_check": verdict,
                       "explanation": "The page gives 52,000 kronor.", "evidence_refs": [ref], "limitations": []})


def id_reply(user: str) -> str:
    packet = json.loads(user[user.index("{"): user.rindex("}") + 1])
    ev = _find(packet, "evidence")
    eid = next(e["evidence_id"] for e in ev if "52,000" in e["text"])
    return json.dumps({"verdict": "refuted", "attribution_check": "not_applicable", "content_check": "refuted",
                       "explanation": "52,000 kronor.", "evidence_ids": [eid], "limitations": []})


def _find(obj, key):
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            got = _find(v, key)
            if got is not None:
                return got
    if isinstance(obj, list):
        for v in obj:
            got = _find(v, key)
            if got is not None:
                return got
    return None


class SelectionTests(unittest.TestCase):
    def test_deterministic_balanced_and_logged(self) -> None:
        cands = []
        n = 0
        for b in ap.TARGETS:
            for g in ap.CLASSES:
                for _ in range(4 if not (b == "never_reached_judge" and g == "insufficient_evidence") else 1):
                    n += 1
                    cands.append({"set": "v1", "id": f"fs{n:03d}", "bucket": b, "gold": g})
        one, notes = ap.select_sample(cands)
        two, _ = ap.select_sample(list(reversed(cands)))
        self.assertEqual(one, two)
        self.assertEqual(len(one), 24)
        self.assertEqual(len({(c["set"], c["id"]) for c in one}), 24)
        self.assertTrue(any("only 1 insufficient_evidence" in x for x in notes))
        self.assertTrue(any("filled 1 slot" in x for x in notes))

    def test_buckets_are_exclusive_in_priority_order(self) -> None:
        pages = [page()]
        rec = record()
        self.assertEqual(ap.bucket_of({**rec, "passages": []}, "refuted", None, pages), "never_reached_judge")
        ran = {**rec, "judge_requests": [{}], "passages": [{"quote": "Part 1. Survey notes."}]}
        self.assertEqual(ap.bucket_of(ran, "refuted", "insufficient_evidence", pages), "insufficient_coverage")
        self.assertEqual(ap.bucket_of(ran, "refuted", "refuted", pages), "originally_correct")
        self.assertIsNone(ap.bucket_of(ran, "refuted", "refuted", []))

    def test_frozen_gold_files_are_read_not_written(self) -> None:
        if not all((ROOT / rel).exists() for rel in ap.LABEL_FILES.values()):
            private_data.missing(self, "frozen labels not on this machine")
        before = {rel: (ROOT / rel).stat().st_mtime_ns for rel in ap.LABEL_FILES.values()}
        gold = ap.load_gold()
        self.assertEqual(len([k for k in gold if k[0] == "v1"]), 40)
        self.assertEqual(before, {rel: (ROOT / rel).stat().st_mtime_ns for rel in ap.LABEL_FILES.values()})


class GateTests(unittest.TestCase):
    def test_cap_and_one_call_per_claim_arm(self) -> None:
        fake = FakeLLM(["{}"] * 5)
        gate = ap.Gate(fake.factory, cap=2, pace_s=0, sleeper=lambda _s: None)
        gate.complete_for(("v", "a", "A"))("s", "u")
        with self.assertRaises(ap.PilotStop):
            gate.complete_for(("v", "a", "A"))("s", "u")
        gate.complete_for(("v", "b", "A"))("s", "u")
        with self.assertRaises(ap.PilotStop):
            gate.complete_for(("v", "c", "A"))("s", "u")
        self.assertEqual((gate.count, len(fake.calls)), (2, 2))

    def test_rate_limit_and_provider_mismatch_stop(self) -> None:
        class RateLimitError(Exception):
            status_code = 429
        gate = ap.Gate(FakeLLM([], error=RateLimitError("429 rate limit")).factory, pace_s=0, sleeper=lambda _s: None)
        with self.assertRaisesRegex(ap.PilotStop, "rate_limit"):
            gate.complete_for(("v", "a", "A"))("s", "u")
        gate = ap.Gate(FakeLLM(["{}"], provider="openrouter").factory, pace_s=0, sleeper=lambda _s: None)
        with self.assertRaisesRegex(ap.PilotStop, "mismatch"):
            gate.complete_for(("v", "a", "A"))("s", "u")

    def test_pacing_between_calls(self) -> None:
        slept = []
        gate = ap.Gate(FakeLLM(["{}", "{}"]).factory, pace_s=4, sleeper=slept.append)
        gate.complete_for(("v", "a", "A"))("s", "u")
        gate.complete_for(("v", "b", "A"))("s", "u")
        self.assertEqual(slept, [4])


class ArmTests(unittest.TestCase):
    def setUp(self) -> None:
        self.saved = judge_evidence.MAX_REPAIRS

    def tearDown(self) -> None:
        judge_evidence.MAX_REPAIRS = self.saved

    def test_arm_a_packet_is_the_shipped_judge_record_packet(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pages" / f"{sha(URL)}.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(page()), encoding="utf-8")
            shipped = FakeLLM([lambda u: shipped_reply(u)])
            rec = record()
            search_evidence._judge_record(rec, getter=lambda _u: (_ for _ in ()).throw(AssertionError("fetch")), judge="llm",
                                          model=None, allow_openrouter_fallback=False, allow_paid=False, cache_dir=Path(tmp),
                                          complete=lambda s, u: shipped.factory(judge_evidence.CallMeter())(s, u),
                                          sleeper=lambda _s: None, rng=lambda: 0.0)
        runner = FakeLLM([lambda u: shipped_reply(u)])
        gate = ap.Gate(runner.factory, pace_s=0, sleeper=lambda _s: None)
        res = ap.judge_claim_arm("A", record(), [page()], gate)
        spans = lambda user: [{k: s[k] for k in ("source_id", "quote", "start", "end")} for s in _find(json.loads(user[user.index("{"):user.rindex("}") + 1]), "supplied_spans")]
        self.assertEqual(spans(runner.calls[0][1]), spans(shipped.calls[0][1]))
        self.assertEqual(runner.calls[0][0], shipped.calls[0][0])  # same shipped system prompt
        self.assertEqual(res["raw_verdict"], rec["judge_requests"][0]["raw_reply"] and json.loads(rec["judge_requests"][0]["raw_reply"])["verdict"])

    def test_arm_b_adds_pieces_and_publishes_through_assess(self) -> None:
        fake = FakeLLM([lambda u: shipped_reply(u)])
        res = ap.judge_claim_arm("B", record(), [page()], ap.Gate(fake.factory, pace_s=0, sleeper=lambda _s: None))
        a = ap.judge_claim_arm("A", record(), [page()], ap.Gate(FakeLLM([lambda u: shipped_reply(u)]).factory, pace_s=0, sleeper=lambda _s: None))
        self.assertGreater(len(res["pieces"]), len(a["pieces"]))
        self.assertEqual((res["called"], res["requests"], res["citation_passed"]), (True, 1, True))
        self.assertEqual(res["published"]["label"], "refuted")
        self.assertEqual(res["published"]["audit_l1"], "passed")

    def test_failed_fetch_stub_without_source_id_is_ignored(self) -> None:
        stub = {"url": "https://example.org/x", "final_url": "https://example.org/x", "fetch_status": "fetch_failed", "body": None}
        fake = FakeLLM([lambda u: shipped_reply(u)])
        res = ap.judge_claim_arm("B", record(), [page(), stub], ap.Gate(fake.factory, pace_s=0, sleeper=lambda _s: None))
        self.assertEqual((res["called"], res["published"]["label"]), (True, "refuted"))

    def test_no_repair_call_on_a_bad_citation(self) -> None:
        fake = FakeLLM([lambda u: shipped_reply(u, tamper=True), lambda u: shipped_reply(u)])
        res = ap.judge_claim_arm("B", record(), [page()], ap.Gate(fake.factory, pace_s=0, sleeper=lambda _s: None))
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(res["requests"], 1)
        self.assertIsNone(res["published"]["label"])  # unpublished: no verdict, not insufficient evidence
        self.assertFalse(res["citation_passed"])

    def test_arm_c_uses_evidence_ids_and_reconstructs_spans(self) -> None:
        fake = FakeLLM([id_reply])
        res = ap.judge_claim_arm("C", record(), [page()], ap.Gate(fake.factory, pace_s=0, sleeper=lambda _s: None))
        self.assertIn("judge-evidence-ids-1", fake.calls[0][0])
        self.assertNotIn('"start"', fake.calls[0][1].split('"evidence"')[1][:2000])
        self.assertEqual(res["published"]["label"], "refuted")
        ref = res["refs"][0]
        self.assertTrue(ref["evidence_id"].startswith("ev_"))
        self.assertIn("52,000", BODY[ref["start"]:ref["end"]])

    def test_no_packet_means_no_call(self) -> None:
        fake = FakeLLM([])
        nothing = dict(page(), body="Tram fares rose in the old town this winter for all riders and visitors.\n" * 3)
        nothing["content_sha256"] = sha(nothing["body"])
        res = ap.judge_claim_arm("A", record(), [nothing], ap.Gate(fake.factory, pace_s=0, sleeper=lambda _s: None))
        self.assertEqual((res["called"], res["outcome"], len(fake.calls)), (False, "no_packet", 0))
        self.assertIsNone(res["published"]["label"])


class EnvAndFreezeTests(unittest.TestCase):
    def test_prepare_env_sets_required_and_drops_other_flags(self) -> None:
        env = {"FACTTHREAD_NO_RELEVANT_PASSAGE": "on", "FACTTHREAD_CITATION_SUBSPAN": "on", "FACTTHREAD_ALLOW_PAID": "true",
               "FACTTHREAD_ADAPTIVE_READING": "on", "PATH": "/bin"}
        ap.prepare_env(env)
        self.assertEqual(env, {"PATH": "/bin", **ap.REQUIRED_ENV})

    def test_output_refused_inside_repo(self) -> None:
        for bad in (ROOT / "data" / "dev" / "eval", ROOT / "x", ROOT):
            with self.assertRaises(SystemExit):
                ap.guard_out(bad)

    def test_changed_manifest_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / "manifest.json").write_text('{"claims": []}', encoding="utf-8")
            (run / "protocol.md").write_text("p", encoding="utf-8")
            (run / "FROZEN.json").write_text(json.dumps({"manifest_sha256": ap.sha256_file(run / "manifest.json"),
                                                         "protocol_sha256": ap.sha256_file(run / "protocol.md")}), encoding="utf-8")
            ap.verify_frozen(run)
            (run / "manifest.json").write_text('{"claims": [1]}', encoding="utf-8")
            with self.assertRaises(ap.PilotStop):
                ap.verify_frozen(run)

    def test_run_and_score_end_to_end_with_fake_client(self) -> None:
        rec = record()
        pages = [page()]
        claim = {"set": "vx", "id": "fx1", "bucket": "insufficient_coverage", "gold": "refuted", "original_published": None,
                 "packet_A": {"digest": ap.packet_digest(ap.arm_packet("A", CLAIM, pages))},
                 "packet_B": {"digest": ap.packet_digest(ap.arm_packet("B", CLAIM, pages))}}
        manifest = {"claims": [claim], "config": {"cap": 3, "pace_s": 0}}
        fake = FakeLLM([lambda u: shipped_reply(u), lambda u: shipped_reply(u), id_reply])
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run"
            run.mkdir()
            (run / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            (run / "protocol.md").write_text(ap.PROTOCOL, encoding="utf-8")
            (run / "FROZEN.json").write_text(json.dumps({"manifest_sha256": ap.sha256_file(run / "manifest.json"),
                                                         "protocol_sha256": ap.sha256_file(run / "protocol.md")}), encoding="utf-8")
            saved = judge_evidence.MAX_REPAIRS
            try:
                with mock.patch.object(ap, "readable_pages", lambda r, cache=None: (pages, pages)):
                    summary = ap.run_pilot(run, factory=fake.factory, sleeper=lambda _s: None, records={("vx", "fx1"): rec},
                                           check_env=False, network_guard=False)
                    out = ap.score(run, records={("vx", "fx1"): rec})
            finally:
                judge_evidence.MAX_REPAIRS = saved
        self.assertEqual((summary["calls_made"], summary["stop"]), (3, None))
        self.assertEqual(out["n_claims"], 1)
        for arm in ap.ARMS:
            self.assertEqual(out["metrics"][arm]["model_calls"], 1)
        self.assertIn(out["decision"]["candidate"], ("ADOPT", "REVISE", "STOP"))


class ResumeTests(unittest.TestCase):
    def _run(self, tmp: str, prior_calls: list, prior_results: list):
        pages = [page()]
        mk = lambda arm: {"digest": ap.packet_digest(ap.arm_packet(arm, CLAIM, pages)), "judge_calls": 1, "est_tokens": 3000}
        claim = {"set": "vx", "id": "fx1", "bucket": "insufficient_coverage", "gold": "refuted", "original_published": None,
                 "packet_A": mk("A"), "packet_B": mk("B")}
        run = Path(tmp) / "run"
        run.mkdir()
        (run / "manifest.json").write_text(json.dumps({"claims": [claim], "config": {"cap": 5, "pace_s": 0}}), encoding="utf-8")
        (run / "protocol.md").write_text(ap.PROTOCOL, encoding="utf-8")
        (run / "FROZEN.json").write_text(json.dumps({"manifest_sha256": ap.sha256_file(run / "manifest.json"),
                                                     "protocol_sha256": ap.sha256_file(run / "protocol.md")}), encoding="utf-8")
        (run / "calls.jsonl").write_text("".join(json.dumps(c) + "\n" for c in prior_calls), encoding="utf-8")
        (run / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in prior_results), encoding="utf-8")
        return run, pages

    def test_resend_once_skip_valid_and_count_failed_requests(self) -> None:
        calls = [{"key": ["vx", "fx1", "A"], "raw_reply": "{}"}, {"key": ["vx", "fx1", "B"], "rate_limited": True, "error": "RateLimited"}]
        results = [{"set": "vx", "id": "fx1", "arm": "A"}]
        fake = FakeLLM([lambda u: shipped_reply(u), id_reply])
        slept = []
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ap, "RESEND_ALLOWED", {("vx", "fx1", "B")}), \
                mock.patch.object(ap, "capture_rate_headers", lambda: None):
            run, pages = self._run(tmp, calls, results)
            plan = ap.resume_plan(run, ap.verify_frozen(run))
            self.assertEqual((plan["calls_so_far"], plan["budget_left"], plan["calls_needed"], plan["resend"]),
                             (2, 3, 2, [("vx", "fx1", "B")]))
            saved = judge_evidence.MAX_REPAIRS
            try:
                with mock.patch.object(ap, "readable_pages", lambda r, cache=None: (pages, pages)):
                    summary = ap.resume_pilot(run, factory=fake.factory, sleeper=slept.append, records={("vx", "fx1"): record()},
                                              check_env=False, network_guard=False, min_gap_s=45)
            finally:
                judge_evidence.MAX_REPAIRS = saved
            self.assertEqual((summary["requests_total"], summary["requests_this_session"], summary["stop"]), (4, 2, None))
            self.assertEqual(len(fake.calls), 2)  # B re-sent once, C; A not repeated
            self.assertEqual(len(slept), 1)
            self.assertGreater(slept[0], 40)
            logged = [json.loads(x) for x in (run / "calls.jsonl").read_text().splitlines()]
            self.assertEqual([c["key"][2] for c in logged], ["A", "B", "B", "C"])
            self.assertIn("gap_before_s", logged[-1])
            self.assertEqual(logged[-1]["prompt_chars"]["system"] > 0, True)
            again = ap.resume_plan(run, ap.verify_frozen(run))
            self.assertEqual((again["calls_needed"], again["resend"]), (0, []))

    def test_unapproved_resend_is_refused(self) -> None:
        calls = [{"key": ["vx", "fx1", "B"], "rate_limited": True}]
        with tempfile.TemporaryDirectory() as tmp:
            run, _ = self._run(tmp, calls, [])
            with self.assertRaises(ap.PilotStop):
                ap.resume_plan(run, ap.verify_frozen(run))

    def test_planner_day_bucket_stop_and_minute_gap(self) -> None:
        gate = ap.Gate(FakeLLM([]).factory, sleeper=lambda _s: None, clock=lambda: 100.0)
        planner = ap.RatePlanner({("v", "a", "A"): 10000, ("v", "b", "A"): 10000}, min_gap_s=45)
        self.assertEqual(planner(("v", "a", "A"), gate), 0.0)
        gate.last_end = 100.0
        gate.last = {"rate_limit_headers": {"x-ratelimit-limit-tokens-minute": "30000",
                                            "x-ratelimit-remaining-tokens-minute": "0",
                                            "x-ratelimit-remaining-tokens-day": "900000"}}
        self.assertAlmostEqual(planner(("v", "b", "A"), gate), 65.0)
        planner2 = ap.RatePlanner({("v", "c", "A"): 10000}, min_gap_s=45)
        gate.last["rate_limit_headers"]["x-ratelimit-remaining-tokens-day"] = "12000"
        with self.assertRaisesRegex(ap.PilotStop, "day token bucket"):
            planner2(("v", "c", "A"), gate)

    def test_rate_limit_error_details_are_logged(self) -> None:
        class RateLimitError(Exception):
            status_code = 429
        err = RateLimitError("429")
        err.attempts = [{"provider": "cerebras", "model": "gpt-oss-120b", "error": "RateLimitError", "http_status": 429,
                         "error_body": {"message": "Tokens per minute limit exceeded"}, "rate_limit_headers": {"retry-after": "7"}}]
        logged = []
        gate = ap.Gate(FakeLLM([], error=err).factory, pace_s=0, sleeper=lambda _s: None, log=logged.append)
        with self.assertRaises(ap.PilotStop):
            gate.complete_for(("v", "a", "A"))("s", "u")
        self.assertEqual(logged[0]["attempts"][0]["error_body"]["message"], "Tokens per minute limit exceeded")
        self.assertEqual(logged[0]["attempts"][0]["rate_limit_headers"], {"retry-after": "7"})


class IsolationTests(unittest.TestCase):
    def test_no_shipped_module_imports_the_runner(self) -> None:
        hits = []
        for folder in ("pipeline", "web", "scripts"):
            for path in sorted((ROOT / folder).glob("*.py")):
                if path.name == "adaptive_pilot.py":
                    continue
                for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                    names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                        [node.module or ""] if isinstance(node, ast.ImportFrom) else []
                    if any(n.split(".")[-1] == "adaptive_pilot" for n in names):
                        hits.append(path.name)
        self.assertEqual(hits, [])

    def test_runner_does_not_touch_env_files(self) -> None:
        source = (ROOT / "scripts" / "adaptive_pilot.py").read_text(encoding="utf-8")
        self.assertNotIn(".env\"", source)
        self.assertNotIn("dotenv", source)


if __name__ == "__main__":
    unittest.main()
