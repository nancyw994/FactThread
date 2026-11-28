"""SSRF guard tests. Offline: DNS and curl are replaced by labeled fakes."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import acquire_url  # noqa: E402
import article_text  # noqa: E402
import safe_fetch  # noqa: E402

PUBLIC = "93.184.216.34"


def resolver_for(table: dict[str, list[str]]):
    def resolve(host: str, port: int) -> list[str]:
        if host in table:
            return table[host]
        raise OSError("fake: no such host")

    return resolve


def headers(status: int, **extra: str) -> str:
    lines = [f"HTTP/1.1 {status} X"] + [f"{k.replace('_', '-')}: {v}" for k, v in extra.items()]
    return "\r\n".join(lines) + "\r\n\r\n"


class Script:
    """Fake curl: returns scripted hops and records argv. LABELED FIXTURE, not a live fetch."""

    def __init__(self, hops: list[dict]):
        self.hops = list(hops)
        self.calls: list[list[str]] = []

    def __call__(self, argv, max_bytes, timeout):
        self.calls.append(argv)
        hop = dict(self.hops.pop(0))
        hop.setdefault("returncode", 0)
        hop.setdefault("stderr", "")
        hop.setdefault("exceeded", False)
        return hop


class AddressPolicyTests(unittest.TestCase):
    def test_non_public_addresses_are_refused(self) -> None:
        for address in [
            "127.0.0.1", "10.1.2.3", "172.16.0.9", "192.168.1.1", "169.254.169.254",
            "100.64.0.1", "0.0.0.0", "224.0.0.1", "::1", "fe80::1", "fc00::1",
            "::ffff:127.0.0.1", "::ffff:10.0.0.1", "2002:7f00:0001::1",
        ]:
            self.assertFalse(safe_fetch.is_public_address(address), address)

    def test_public_addresses_are_allowed(self) -> None:
        for address in [PUBLIC, "8.8.8.8", "2606:2800:220:1:248:1893:25c8:1946"]:
            self.assertTrue(safe_fetch.is_public_address(address), address)


class ValidateUrlTests(unittest.TestCase):
    def check(self, url: str, table=None):
        return safe_fetch.validate_url(url, resolver=resolver_for(table or {"example.com": [PUBLIC]}))

    def test_good_url_resolves_to_pinned_addresses(self) -> None:
        target = self.check("https://example.com/a?b=1")
        self.assertEqual((target["host"], target["port"], target["addresses"]), ("example.com", 443, [PUBLIC]))

    def test_scheme_allowlist(self) -> None:
        for url in ["file:///etc/passwd", "ftp://example.com/x", "gopher://example.com", "javascript:alert(1)", "//example.com"]:
            with self.assertRaises(safe_fetch.UnsafeUrl, msg=url):
                self.check(url)

    def test_credentials_ports_and_junk_are_refused(self) -> None:
        for url in [
            "https://user:pw@example.com/", "https://user@example.com/", "https://example.com:22/",
            "https://example.com:6379/", "", "https://", "https://exa mple.com/", "https://example.com/\nHost: evil",
        ]:
            with self.assertRaises(safe_fetch.UnsafeUrl, msg=repr(url)):
                self.check(url)

    def test_ip_literals_and_odd_spellings_are_refused_after_resolution(self) -> None:
        table = {
            "127.0.0.1": ["127.0.0.1"], "localhost": ["127.0.0.1", "::1"], "2130706433": ["127.0.0.1"],
            "0x7f.1": ["127.0.0.1"], "metadata": ["169.254.169.254"], "[::1]": ["::1"], "::1": ["::1"],
        }
        for url in ["http://127.0.0.1/", "http://localhost/", "http://2130706433/", "http://0x7f.1/", "http://metadata/", "http://[::1]/"]:
            with self.assertRaises(safe_fetch.UnsafeUrl, msg=url):
                self.check(url, table)

    def test_any_private_answer_among_several_blocks_the_host(self) -> None:
        with self.assertRaises(safe_fetch.UnsafeUrl):
            self.check("https://mixed.example/", {"mixed.example": [PUBLIC, "10.0.0.5"]})

    def test_unresolvable_host_is_refused(self) -> None:
        with self.assertRaises(safe_fetch.UnsafeUrl):
            self.check("https://nope.invalid/")


class FetchTests(unittest.TestCase):
    def fetch(self, script: Script, url="https://example.com/start", table=None, **kw):
        return safe_fetch.fetch(
            url, user_agent="UA", resolver=resolver_for(table or {"example.com": [PUBLIC], "other.example": ["8.8.8.8"]}),
            runner=script, **kw,
        )

    def test_plain_fetch_returns_body_and_pins_the_address(self) -> None:
        script = Script([{"headers": headers(200, content_type="text/html; charset=utf-8"), "body": "hi é".encode()}])
        result = self.fetch(script)
        self.assertEqual((result["http_status"], result["raw"], result["error"], result["truncated"]), (200, "hi é", None, False))
        argv = script.calls[0]
        self.assertIn(f"example.com:443:{PUBLIC}", argv)
        self.assertNotIn("-L", argv)
        self.assertEqual(argv[argv.index("--proto") + 1], "=http,https")

    def test_redirect_to_private_address_is_blocked_on_the_hop(self) -> None:
        script = Script([{"headers": headers(302, location="http://169.254.169.254/latest/meta-data"), "body": b""}])
        result = self.fetch(script, table={"example.com": [PUBLIC], "169.254.169.254": ["169.254.169.254"]})
        self.assertTrue(result["blocked"])
        self.assertIn("blocked", result["error"])
        self.assertEqual(len(script.calls), 1, "the private hop must never be requested")

    def test_redirect_to_hostname_that_resolves_private_is_blocked(self) -> None:
        script = Script([{"headers": headers(301, location="https://rebind.example/x"), "body": b""}])
        result = self.fetch(script, table={"example.com": [PUBLIC], "rebind.example": ["192.168.0.10"]})
        self.assertTrue(result["blocked"])
        self.assertEqual(len(script.calls), 1)

    def test_relative_and_public_redirects_are_followed(self) -> None:
        script = Script([
            {"headers": headers(301, location="/moved"), "body": b""},
            {"headers": headers(307, location="https://other.example/final"), "body": b""},
            {"headers": headers(200), "body": b"done"},
        ])
        result = self.fetch(script)
        self.assertEqual((result["raw"], result["final_url"]), ("done", "https://other.example/final"))
        self.assertEqual(result["redirects"], ["https://example.com/start", "https://example.com/moved"])
        self.assertIn("other.example:443:8.8.8.8", script.calls[2])

    def test_redirect_to_non_http_scheme_is_blocked(self) -> None:
        script = Script([{"headers": headers(302, location="file:///etc/passwd"), "body": b""}])
        self.assertTrue(self.fetch(script)["blocked"])

    def test_redirect_loop_is_bounded(self) -> None:
        script = Script([{"headers": headers(302, location="/again"), "body": b""}] * 4)
        result = self.fetch(script, max_redirects=3)
        self.assertEqual(result["error"], "重定向次数过多。")
        self.assertFalse(result["blocked"])

    def test_body_over_the_size_limit_is_marked_truncated(self) -> None:
        script = Script([{"headers": headers(200), "body": b"x" * 10, "exceeded": True, "returncode": -9}])
        result = self.fetch(script, max_bytes=10)
        self.assertTrue(result["truncated"])
        self.assertIsNone(result["error"])

    def test_declared_length_larger_than_body_is_truncated(self) -> None:
        script = Script([{"headers": headers(200, content_length="500"), "body": b"short"}])
        self.assertTrue(self.fetch(script)["truncated"])

    def test_http_error_and_transport_error_are_returned_not_raised(self) -> None:
        result = self.fetch(Script([{"headers": headers(404), "body": b"nope"}]))
        self.assertEqual((result["http_status"], result["error"], result["raw"]), (404, "HTTP 404", ""))
        result = self.fetch(Script([{"headers": "", "body": b"", "returncode": 28, "stderr": "timed out"}]))
        self.assertEqual(result["error"], "timed out")
        self.assertFalse(result["blocked"])

    def test_http_1_1_flag_is_passed_through(self) -> None:
        script = Script([{"headers": headers(200), "body": b"x"}])
        self.fetch(script, http1=True)
        self.assertIn("--http1.1", script.calls[0])


class WiringTests(unittest.TestCase):
    """The shared fetch paths really use the guard (no getter supplied, DNS faked)."""

    def setUp(self) -> None:
        self.original = safe_fetch.system_resolver
        safe_fetch.system_resolver = resolver_for({"intranet.example": ["10.0.0.7"]})

    def tearDown(self) -> None:
        safe_fetch.system_resolver = self.original

    def test_acquire_url_fetch_page_refuses_internal_host(self) -> None:
        page = acquire_url.fetch_page("http://intranet.example/admin")
        self.assertEqual(page["fetch_status"], "fetch_failed")
        self.assertIn("blocked", page["error"])
        self.assertEqual(page["body"], "")

    def test_article_fetch_reports_a_policy_refusal(self) -> None:
        result = article_text.fetch_article("http://intranet.example/story")
        self.assertFalse(result["ok"])
        self.assertTrue(result.get("blocked"))

    def test_article_fetch_refuses_file_scheme_before_any_network(self) -> None:
        self.assertFalse(article_text.fetch_article("file:///etc/passwd")["ok"])


class NoThirdPartyReaderTests(unittest.TestCase):
    """User URLs on the current server path must never be forwarded to the r.jina.ai reader.

    pipeline/fetch_article.py (legacy web/server.py only) still has that fallback; it is
    deliberately not imported by anything the check server loads.
    """

    PATH_FILES = ["safe_fetch.py", "article_text.py", "acquire_url.py", "acquire_evidence.py", "search_evidence.py"]

    def test_current_fetch_path_has_no_reader_proxy_or_legacy_fetcher(self) -> None:
        for name in self.PATH_FILES:
            text = (ROOT / "pipeline" / name).read_text(encoding="utf-8").lower()
            self.assertNotIn("jina", text, name)
            self.assertNotIn("import fetch_article", text, name)
        server = (ROOT / "web" / "check_server.py").read_text(encoding="utf-8")
        articles = (ROOT / "web" / "articles.py").read_text(encoding="utf-8")
        for text in (server, articles):
            self.assertNotIn("import fetch_article", text)
            self.assertNotIn("from fetch_article", text)
            self.assertNotIn("jina", text.lower())

    def test_only_the_validated_target_is_ever_requested(self) -> None:
        script = Script([{"headers": headers(200), "body": b"ok"}])
        safe_fetch.fetch("https://example.com/a", user_agent="UA", resolver=resolver_for({"example.com": [PUBLIC]}), runner=script)
        self.assertEqual([call[-1] for call in script.calls], ["https://example.com/a"])


if __name__ == "__main__":
    unittest.main()


class ProxyBypassTests(unittest.TestCase):
    """Slice 14: a configured proxy must not resolve the name instead of the pinned address."""

    def test_curl_ignores_proxy_settings_and_curlrc(self) -> None:
        import os
        from unittest import mock

        import safe_fetch

        with mock.patch.dict(os.environ, {"HTTPS_PROXY": "http://proxy.invalid:3128", "http_proxy": "http://p:1",
                                          "ALL_PROXY": "socks5://p:1", "NO_PROXY": "x"}):
            env = safe_fetch._no_proxy_env()
        self.assertFalse({k for k in env if k.lower() in {"https_proxy", "http_proxy", "all_proxy", "no_proxy"}})
        self.assertEqual(env["CURL_HOME"], "/nonexistent")
        script = Script([{"headers": headers(200, content_type="text/html"), "body": b"<p>x</p>"}])
        safe_fetch.fetch("https://example.com/", user_agent="UA", resolver=resolver_for({"example.com": [PUBLIC]}),
                         runner=script)
        argv = script.calls[0]
        self.assertEqual(argv[1], "-q")
        self.assertEqual(argv[argv.index("--noproxy") + 1], "*")
