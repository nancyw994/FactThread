"""A provider exception that cannot be deep-copied (as the OpenAI SDK's connection and status errors cannot) must be
recorded as a normal "error" outcome, with the ledger entry finalised. It used to raise a TypeError inside Outcome.public()
and leave the entry "in_flight" (found in the Tavily A/B eval, attempt 2, when the network dropped)."""

from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import scheduler as sch  # noqa: E402
from test_scheduler import make, req  # noqa: E402


class SdkLikeError(Exception):
    """Like openai.APIConnectionError: __init__ takes keyword-only arguments, so copy.deepcopy() fails."""

    def __init__(self, *, request: object):
        super().__init__("Connection error.")
        self.request = request


class SdkLikeStatusError(Exception):
    def __init__(self, message: str, *, response: object, body: object):
        super().__init__(message)
        self.response, self.body, self.status_code = response, body, 429


class UndeepcopyableErrorTests(unittest.TestCase):
    def test_the_fake_error_really_cannot_be_deep_copied(self) -> None:
        with self.assertRaises(TypeError):
            copy.deepcopy(SdkLikeError(request=object()))

    def test_connection_error_is_an_error_outcome_and_the_ledger_entry_is_finalised(self) -> None:
        s, _clock, prov = make(fail={0: SdkLikeError(request=object())})
        out = s.submit(req(0))
        self.assertEqual(out.status, "error")
        self.assertEqual(out.detail, "SdkLikeError")
        self.assertIsInstance(out.error, SdkLikeError)
        self.assertEqual(s.ledger["r0"]["status"], "error")      # not left "in_flight"
        self.assertNotIn("error", s.ledger["r0"])
        self.assertEqual((s.requests_sent, len(prov.calls)), (1, 1))   # the attempt is still counted

    def test_rate_limit_error_of_that_shape_is_still_a_429_outcome(self) -> None:
        s, _clock, _prov = make(fail={0: SdkLikeStatusError("slow down", response=object(), body={})})
        out = s.submit(req(0))
        self.assertEqual(out.status, "rate_limited")
        self.assertEqual(s.ledger["r0"]["status"], "rate_limited")

    def test_public_leaves_out_result_and_error_and_keeps_every_other_field(self) -> None:
        out = sch.Outcome("r1", "ok", result={"x": 1}, waited_s=1.5, latency_s=0.25, tokens_charged=7,
                          retry_at=3.0, detail="d", error=SdkLikeError(request=object()))
        self.assertEqual(out.public(), {"request_id": "r1", "status": "ok", "waited_s": 1.5, "latency_s": 0.25,
                                        "tokens_charged": 7, "retry_at": 3.0, "detail": "d"})


if __name__ == "__main__":
    unittest.main()
