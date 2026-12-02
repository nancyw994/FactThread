"""Sprint 2 product UI (web/unified.html, behind FACTTHREAD_UNIFIED_INPUT): static checks that do not need a
browser. The interaction loop itself is exercised end to end in tests/test_unified_input.py and by the offline
screenshot run (Sprint 2 report)."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

PAGE = Path(__file__).resolve().parents[1] / "web" / "unified.html"


class UnifiedPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.html = PAGE.read_text(encoding="utf-8")

    def test_self_contained_no_external_loads(self) -> None:
        # no CDN script, stylesheet, font or image: the dev page works offline and leaks nothing
        for tag in re.findall(r"<(?:script|link|img|iframe)[^>]*>", self.html, re.I):
            self.assertNotRegex(tag, r"(?:src|href)\s*=\s*[\"']?(?:https?:)?//", tag)
        self.assertNotIn("@import", self.html)
        self.assertNotRegex(self.html, r"url\(\s*[\"']?https?:")

    def test_offline_results_are_labelled(self) -> None:
        for label in ("SIMULATED", "SIMULATED RECORD", "Offline dev mode", "no model call"):
            self.assertIn(label, self.html)

    def test_document_flow_stays_in_the_conversation(self) -> None:
        self.assertNotRegex(self.html, r"location(?:\.href)?\s*=|window\.open\(|href=[\"']/article")
        for endpoint in ("/api/unified", "/api/articles/", "/check", "/cancel", "/api/upload", "/api/jobs/"):
            self.assertIn(endpoint, self.html)

    def test_record_answers_and_new_tasks_are_distinguished(self) -> None:
        for answer in ("why", "evidence", "sources", "uncertain", "warning", "excerpt"):
            self.assertIn(f'["{answer}",', self.html)
        self.assertIn('intent: "record_answer"', self.html)
        self.assertIn("new task", self.html)

    def test_image_support_is_not_overstated(self) -> None:
        self.assertIn("Images are not supported on this server", self.html)
        self.assertIn("authentic", self.html)

    def test_composer_is_not_fixed_over_the_thread(self) -> None:
        # Sprint 1 bug: a position:fixed composer covered the last message. Now the scroll area and the composer are
        # flex siblings.
        composer_css = re.search(r"\.composer-wrap\s*\{([^}]*)\}", self.html).group(1)
        self.assertNotIn("fixed", composer_css)
        self.assertRegex(self.html, r"\.scroll\s*\{[^}]*overflow-y:\s*auto")

    def test_untrusted_text_is_escaped(self) -> None:
        self.assertIn("const esc = ", self.html)
        self.assertIn("safeUrl", self.html)
        self.assertIn('rel="noopener noreferrer"', self.html)


if __name__ == "__main__":
    unittest.main()
