"""t245u Phase 3 (offline; scripted model, fixture search/pages; no network, no model, no Tavily):

* article mode: selected claims go through the integrated verifier (web/integrated_product.run) with the configured
  search provider; flags off keep the shipped baseline (and its provider adapter);
* interactive clarification: a clarification_required run offers readings; picking one or answering in your own words
  checks an explicit claim as a new run (POST /api/jobs/<id>/clarify);
* English UI: every Chinese UI literal of the modules that feed the chat views has an English rendering
  (web/ui_text_en.py), applied only when the chat page asks (X-FactThread-Lang: en); user/source text is never touched."""

from __future__ import annotations

import ast
import json
import os
import sys
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "pipeline"), str(ROOT / "web"), str(ROOT / "tests")]

import check_server  # noqa: E402
import integrated_product  # noqa: E402
import product_search  # noqa: E402
import ui_text_en  # noqa: E402
import test_integrated_product as P  # noqa: E402
import test_integrated_verification as T  # noqa: E402
from network_guard import NoNetworkTestCase  # noqa: E402

UI, ALG = integrated_product.FLAG, "FACTTHREAD_INTEGRATED_VERIFICATION"
UI_MODULES = ["web/check_server.py", "web/integrated_product.py", "web/articles.py", "web/product_search.py",
              "pipeline/claim_card.py", "pipeline/verdicts.py", "pipeline/provenance.py", "pipeline/safe_fetch.py",
              "pipeline/ingest_document.py", "pipeline/extract_claims.py", "pipeline/article_text.py"]


def _ui_literals(path: Path) -> list[str]:
    """Chinese string literals that can reach a view: no docstrings, no regular expressions or character sets, no
    Markdown-export lines (the .md export stays in the original language), f-strings with their values as 'X'."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs, parts = set(), set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body and \
                isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant):
            docs.add(id(n.body[0].value))
        if isinstance(n, ast.JoinedStr):
            parts.update(id(v) for v in n.values)
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs | parts:
            s = n.value
        elif isinstance(n, ast.JoinedStr):
            s = "".join(v.value if isinstance(v, ast.Constant) else "X" for v in n.values)
        else:
            continue
        if not ui_text_en.CJK.search(s) or "\\" in s or "(?" in s or s.startswith(("#", "- ", "[")) or len(s.strip()) <= 2:
            continue
        if all(ch in "\"'“”‘’「」『』([{<（【《〈)]}>）】》〉。，、；：…！？ \n" for ch in s):
            continue
        out.append(s)
    return out


class EnglishUiTests(NoNetworkTestCase):
    def test_every_chinese_ui_literal_has_english(self):
        missing = []
        for rel in UI_MODULES:
            for s in _ui_literals(ROOT / rel):
                en = ui_text_en.text(s)
                if ui_text_en.CJK.search(en):
                    missing.append(f"{rel}: {s!r} -> {en!r}")
        self.assertEqual(missing, [], "\n".join(missing[:40]))

    def test_composed_strings(self):
        t = ui_text_en.text
        self.assertEqual(t("核查没有完成（SearchRateLimited）。the backend is benched"), "The check did not finish (SearchRateLimited). the backend is benched")
        self.assertEqual(t("核查单元 U1（time）：未核实（证据：ev_1）"), "Unit U1 (time): Not verified (evidence: ev_1)")
        self.assertEqual(t("blocked: 主机名无法解析。"), "blocked: The host name could not be resolved.")
        self.assertEqual(t("支持；反驳"), "Supported; Refuted")
        self.assertEqual(t("plain English stays"), "plain English stays")
        self.assertEqual(t("OCR 和可见文字检查只能读出图中的字，不能证明图片是否真实或是否被篡改。"),
                         "OCR and visible-text checks only read the words in an image; they cannot show whether the image is genuine or altered.")

    def test_content_is_never_translated(self):
        payload = {"claim": "支持", "quote": "证据不足", "title": "反驳", "explanation": "需要澄清",
                   "messages": [{"role": "user", "text": "支持"}, {"role": "assistant", "text": "支持"}],
                   "verdict_label": "证据不足"}
        out = ui_text_en.translate(payload)
        self.assertEqual((out["claim"], out["quote"], out["title"], out["explanation"]), ("支持", "证据不足", "反驳", "需要澄清"))
        self.assertEqual(out["messages"][0]["text"], "支持")
        self.assertEqual(out["messages"][1]["text"], "Supported")
        self.assertEqual(out["verdict_label"], "Insufficient evidence")

    def test_server_answers_english_only_on_request(self):
        with mock.patch.dict(os.environ, {UI: "on", ALG: "on"}), \
                mock.patch.object(integrated_product, "_live_complete", P.no_live):
            def forged(_by_url):
                return T.reply("supported", [T.unit("U1", T.QCLAIM, "supported", ["ev_0000000000000000"])], ["ev_0000000000000000"])
            with P.Server(T.Search(pages=T.pages_quake()), P.Getter(T.pages_quake()), T.Scripted(forged, forged)) as s:
                job = s.check(T.QCLAIM)
                zh = s.wait(job["id"])
                req = urllib.request.Request(f"{s.base}/api/jobs/{job['id']}", headers={ui_text_en.LANG_HEADER: "en"})
                with urllib.request.urlopen(req) as r:
                    en = json.load(r)
        self.assertEqual(zh["assessment"]["workflow_zh"], "未完成（执行失败）")              # default: unchanged
        self.assertEqual(en["assessment"]["workflow_zh"], "Not finished (execution failure)")
        self.assertEqual(en["claim"], zh["claim"])
        blob = json.dumps({k: v for k, v in en.items() if k not in ("claim",)}, ensure_ascii=False)
        leftovers = sorted({m for m in ui_text_en.CJK.findall(blob)})
        self.assertEqual(leftovers, [], blob[:2000])

    def test_chat_page_asks_for_english_and_shows_a_validation_reason(self):
        html = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")
        self.assertIn('"X-FactThread-Lang": "en"', html)
        self.assertIn("val.reason || val.status", html)
        self.assertNotIn('"The part list failed validation (" + (val.errors || []).join("; ") + ")', html)


# ------------------------------------------------------------------------------------------------ clarification
class ClarificationTests(P.Base):
    def test_clarification_is_in_conversation_history_after_restart(self):
        with P.Server(T.Search(pages={}), P.Getter({}), T.Scripted()) as s:
            status, conv = s.req("POST", "/api/conversations", {"title": "Synthetic"})
            self.assertEqual(status, 201)
            status, posted = s.req("POST", f"/api/conversations/{conv['id']}/messages", {"text": "Taylor won in 2004."})
            self.assertEqual(status, 202)
            first = s.wait(posted["run"]["id"])
            self.assertEqual(first["outcome"], "clarification_required")
            status, revised = s.req("POST", f"/api/jobs/{first['id']}/clarify",
                                    {"choice": "answer", "answer": "Taylor won the 2004 city race."})
            self.assertEqual(status, 202)
            s.wait(revised["id"])
            reloaded = check_server.App(jobs_dir=s.app.jobs_dir, cache_dir=s.app.cache_dir)
            history = reloaded.conversation(conv["id"])
            self.assertEqual([m["role"] for m in history["messages"]], ["user", "assistant", "user", "assistant"])
            self.assertEqual(history["messages"][-1]["run_id"], revised["id"])
            self.assertIn("Taylor won the 2004 city race.", history["messages"][-2]["text"])
            self.assertIn(revised["id"], history["runs"])

    def test_underspecified_event_asks_before_search_and_can_be_resubmitted(self):
        search = T.Search(pages={})
        getter = mock.Mock(side_effect=AssertionError("unexpected fetch"))
        complete = mock.Mock(side_effect=AssertionError("unexpected model"))
        with P.Server(search, getter, complete) as s:
            first = s.wait(s.check("Taylor won in 2004.")["id"])
            self.assertEqual(first["outcome"], "clarification_required")
            self.assertIn("event", first["clarification"]["question"])
            self.assertFalse(search.queries or getter.called or complete.called)
            status, view = s.req("POST", f"/api/jobs/{first['id']}/clarify",
                                 {"choice": "answer", "answer": "Taylor won the 2004 city race."})
            self.assertEqual(status, 202)
            self.assertEqual(view["claim"], "Taylor won the 2004 city race.")
            self.assertEqual(view["clarification_of"], first["id"])
            s.wait(view["id"])

    def test_event_gate_does_not_capture_explicit_contests(self):
        self.assertTrue(integrated_product._missing_event_context("Pat Lee lost during 2012."))
        self.assertFalse(integrated_product._missing_event_context("Pat Lee lost the 2012 election."))
        self.assertFalse(integrated_product._missing_event_context("The team won the cup in 2012."))

    def _server_with_plan(self, complete):
        orig = T.QUOTE_CLAIM
        patch = mock.patch.object(check_server, "_user_claim_plan",
                                  lambda text, complete=None: {"plan": T.quote_plan()} if text == orig else None)
        patch.start()
        self.addCleanup(patch.stop)
        return P.Server(T.Search(pages=T.quote_pages()), P.Getter(T.quote_pages()), complete)

    @staticmethod
    def _clar_reply(by_url):
        e = by_url[T.QPAGE][0]
        return T.reply("supported", [T.unit("U1", "The quoted words appear in a record of the statement", "supported", [e],
                                            kind="quotation", consistency="exact", material_difference=False)], [e])

    def test_options_are_offered_and_a_pick_is_checked_as_a_new_run(self):
        complete = T.Scripted(self._clar_reply, self._clar_reply, self._clar_reply, self._clar_reply)
        with self._server_with_plan(complete) as s:
            first = s.wait(s.check(T.QUOTE_CLAIM)["id"])
            self.assertEqual(first["outcome"], "clarification_required")
            c = first["clarification"]
            self.assertTrue(c["question"])
            ids = [o["id"] for o in c["options"]]
            self.assertEqual(ids, ["attribution", "proposition"])
            att = c["options"][0]["claim"]
            self.assertTrue(att.startswith('Jane Q. Public said "This study links two chemicals'), att)
            status, view = s.req("POST", f"/api/jobs/{first['id']}/clarify", {"choice": "attribution"})
            self.assertEqual(status, 202, view)
            self.assertNotEqual(view["id"], first["id"])
            self.assertEqual(view["claim"], att)
            self.assertEqual(view["clarification_of"], first["id"])
            done = s.wait(view["id"])
            self.assertNotEqual(done["outcome"], "clarification_required")   # the explicit claim needs no clarification
            again = s.wait(first["id"])
            self.assertEqual(again["outcome"], "clarification_required")      # the original run is unchanged

    def test_answers_in_your_own_words(self):
        rec = {"claim": T.QUOTE_CLAIM, "integrated": {"original_claim": T.QUOTE_CLAIM, "outcome": {"status": "clarification_required"},
                                                       "quotation_readings": {"attribution": {}, "clarification": {"question": "Who?"}}}}
        self.assertEqual(integrated_product.clarified_claim(rec, "answer", "Dr. Ana Ruiz"),
                         'Dr. Ana Ruiz said "This study links two chemicals to a higher risk of disease and demands further investigation."')
        own = "The study found a link between two chemicals and disease risk."
        self.assertEqual(integrated_product.clarified_claim(rec, "answer", own), own)
        self.assertEqual([o["id"] for o in integrated_product.clarification_options(rec)["options"]], ["proposition"])  # no speaker known
        with self.assertRaises(ValueError):
            integrated_product.clarified_claim(rec, "answer", "  ")
        with self.assertRaises(ValueError):
            integrated_product.clarified_claim(rec, "attribution")
        done = {"integrated": {"outcome": {"status": "completed"}}}
        with self.assertRaises(ValueError):
            integrated_product.clarified_claim(done, "proposition")

    def test_clarify_endpoint_refuses_bad_requests(self):
        with P.Server(T.Search(pages=T.pages_quake()), P.Getter(T.pages_quake()), T.Scripted(T.approx_supported)) as s:
            done = s.wait(s.check(T.QCLAIM)["id"])
            status, body = s.req("POST", f"/api/jobs/{done['id']}/clarify", {"choice": "proposition"})
            self.assertEqual(status, 400, body)
            status, _ = s.req("POST", "/api/jobs/nope/clarify", {"choice": "proposition"})
            self.assertEqual(status, 404)


# ------------------------------------------------------------------------------------------------ article mode
ARTICLE = T.QCLAIM + " " + "Quakeland is a fictional country used in these tests."


def _extract(text, repair):
    return {"claims": [{"source_quote": T.QCLAIM, "normalized_claim": T.QCLAIM, "category": "checkable_fact", "missing_context": []}]}


def _wait(book, article_id, timeout=8):
    deadline = time.time() + timeout
    while time.time() < deadline:
        snap = book.snapshot(article_id)
        if snap["status"] != "running":
            return snap
        time.sleep(0.02)
    raise AssertionError("article stayed running")


class ArticleModeTests(NoNetworkTestCase):
    def _book(self, search, complete):
        book = check_server.article_mode.ArticleBook(view=check_server.public_view, extract=_extract, search=search,
                                                     getter=P.Getter(T.pages_quake()), complete=complete)
        snap = _wait(book, book.start_extract(ARTICLE)["id"])
        cid = snap["candidates"][0]["id"]
        return book, snap["id"], cid

    def test_integrated_candidate_checks_article_claims_with_the_provider_search(self):
        provider = T.Search(pages=T.pages_quake())
        with mock.patch.dict(os.environ, {UI: "on", ALG: "on"}), \
                mock.patch.object(integrated_product, "_live_complete", P.no_live), \
                mock.patch.object(product_search, "summary", lambda scoped: {"calls": len(scoped.queries)}):
            complete = T.Scripted(T.approx_supported, T.approx_supported)
            book, aid, cid = self._book(None, complete)
            book.search_provider = lambda: (provider, {"requested": "tavily", "used": "tavily", "fallback": None, "notice": "x"})
            book.start_check(aid, [cid], {})
            _wait(book, aid)
            rec = book.claim_record(aid, cid)["record"]
        self.assertEqual(rec["verifier"], integrated_product.active_version())
        self.assertEqual(rec["verdict"], "supported")
        self.assertTrue(provider.queries)                                   # the provider search answered
        self.assertEqual(rec["search_provider"]["used"], "tavily")
        self.assertNotIn("notice", rec["search_provider"])
        self.assertEqual(len(complete.calls), 1)

    def test_flags_off_keep_the_shipped_baseline(self):
        seen = {}

        def baseline_search(q, limit=5):
            seen.setdefault("q", []).append(q)
            return [{"url": T.OFFICIAL, "title": "Quakeland", "quote": "every 13 years"}], None

        with mock.patch.dict(os.environ, {UI: "off", ALG: "off"}), \
                mock.patch.object(product_search, "baseline", lambda scoped: baseline_search), \
                mock.patch.object(product_search, "summary", lambda scoped: {"calls": 1}):
            book, aid, cid = self._book(None, P.baseline_judge if hasattr(P, "baseline_judge") else _baseline_judge)
            book.search_provider = lambda: (object(), {"requested": "tavily", "used": "tavily", "fallback": None})
            book.start_check(aid, [cid], {})
            _wait(book, aid)
            rec = book.claim_record(aid, cid)["record"]
        self.assertFalse(integrated_product.is_integrated(rec))
        self.assertTrue(seen.get("q"))                                      # the provider went through the baseline adapter
        self.assertEqual(rec["search_provider"]["used"], "tavily")

    def test_server_wires_the_article_search_provider(self):
        app = check_server.App(search=None, getter=None, complete=None)
        self.assertIsNotNone(app.articles.search_provider)
        with mock.patch.dict(os.environ, {product_search.PROVIDER_ENV: ""}):
            scoped, info = app.articles.search_provider()
        self.assertIsNone(scoped)
        self.assertEqual(info["used"], "default")


def _baseline_judge(system, user):
    import injection
    span = injection.packet_from_user(user)["supplied_spans"][0]
    return json.dumps({"verdict": "supported", "explanation": "x", "evidence_refs": [span], "limitations": []})


if __name__ == "__main__":
    unittest.main()
