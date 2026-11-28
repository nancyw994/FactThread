"""Free model requests must not fall through to paid models."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import llm_client  # noqa: E402


class RouteModelTests(unittest.TestCase):
    def setUp(self) -> None:
        self._openrouter = llm_client.ALLOW_OPENROUTER_FALLBACK
        self._paid = llm_client.ALLOW_PAID

    def tearDown(self) -> None:
        llm_client.ALLOW_OPENROUTER_FALLBACK = self._openrouter
        llm_client.ALLOW_PAID = self._paid

    def _flags(self, *, openrouter: bool, paid: bool) -> None:
        llm_client.ALLOW_OPENROUTER_FALLBACK = openrouter
        llm_client.ALLOW_PAID = paid

    def test_free_mode_keeps_groq_and_skips_the_billed_openrouter_id(self) -> None:
        self._flags(openrouter=True, paid=False)
        self.assertEqual(llm_client.DEFAULT_MODEL, "openai/gpt-oss-120b")
        chain = llm_client.provider_chain(llm_client.DEFAULT_MODEL)
        self.assertEqual([item["provider"] for item in chain], ["groq"])
        self.assertEqual(chain[0]["model"], "openai/gpt-oss-120b")
        self.assertEqual(chain[0]["route_reason"], "groq_primary")
        self.assertTrue(llm_client.confirmed_free("groq", "openai/gpt-oss-120b"))
        self.assertFalse(llm_client.confirmed_free("openrouter", "openai/gpt-oss-120b"))

    def test_paid_mode_can_send_the_same_id_to_openrouter(self) -> None:
        self._flags(openrouter=True, paid=True)
        chain = llm_client.provider_chain(llm_client.DEFAULT_MODEL)
        self.assertEqual([item["provider"] for item in chain], ["groq", "openrouter"])
        self.assertEqual(chain[1]["model"], "openai/gpt-oss-120b")
        self.assertEqual(chain[1]["route_reason"], "openrouter_same_model")
        self.assertEqual(chain[1]["models"], ["openai/gpt-oss-120b"])
        self.assertNotIn("openai/gpt-5.6-terra", chain[1]["models"])

    def test_free_router_stays_free(self) -> None:
        self.assertEqual(llm_client.route_models("openrouter/free"), ["openrouter/free"])

    def test_free_variant_stays_free(self) -> None:
        self.assertEqual(llm_client.route_models("example/model:free"), ["example/model:free"])

    def test_nemotron_free_stays_free(self) -> None:
        model = "nvidia/nemotron-3.5-super-vl:free"
        self.assertEqual(llm_client.route_models(model), [model])

    def test_an_unconfirmed_model_is_not_routed_when_paid_is_off(self) -> None:
        self._flags(openrouter=True, paid=False)
        model = "anthropic/claude-sonnet-5"
        self.assertEqual(llm_client.route_models(model), [])
        self.assertEqual(llm_client.provider_chain(model), [])
        with self.assertRaises(RuntimeError) as caught:
            llm_client.available_targets(model)
        self.assertIn("not a confirmed free model", str(caught.exception))
        self.assertIn("Paid models are not allowed", str(caught.exception))

    def test_paid_model_adds_fallbacks_only_when_paid_is_allowed(self) -> None:
        self._flags(openrouter=True, paid=True)
        model = "anthropic/claude-sonnet-5"
        routed = llm_client.route_models(model)
        self.assertEqual(routed[0], model)
        self.assertEqual(routed[1:], list(llm_client.FALLBACK_MODELS))

    def test_disabled_openrouter_fallback_does_not_call_openrouter(self) -> None:
        calls: list[str] = []
        original_lookup, original_client = self._patch_keys()
        self._flags(openrouter=False, paid=True)

        def send(client, target):
            calls.append(target["provider"])
            error = RuntimeError("rate limit")
            error.status_code = 429
            raise error

        try:
            with self.assertRaises(RuntimeError) as caught:
                llm_client.call_with_fallback(llm_client.DEFAULT_MODEL, send)
        finally:
            llm_client.lookup_key = original_lookup
            llm_client._client = original_client
        self.assertEqual(calls, ["groq"])
        self.assertIsInstance(caught.exception, llm_client.RateLimited)
        self.assertIn("groq", str(caught.exception))
        self.assertNotIn("openrouter", calls)

    def test_retry_after_is_kept_on_the_rate_limit(self) -> None:
        original_lookup, original_client = self._patch_keys()
        self._flags(openrouter=False, paid=False)

        class Response:
            headers = {"retry-after": "15"}

        def send(client, target):
            error = RuntimeError("429")
            error.status_code = 429
            error.response = Response()
            raise error

        try:
            with self.assertRaises(llm_client.RateLimited) as caught:
                llm_client.call_with_fallback(llm_client.DEFAULT_MODEL, send)
        finally:
            llm_client.lookup_key = original_lookup
            llm_client._client = original_client
        self.assertEqual(caught.exception.retry_after, 15)

    def _patch_keys(self):
        original_lookup = llm_client.lookup_key
        original_client = llm_client._client
        llm_client.lookup_key = lambda name: ("test-key", "ok")
        llm_client._client = lambda target: object()
        return original_lookup, original_client

    def test_free_mode_does_not_fall_through_to_openrouter(self) -> None:
        calls: list[str] = []
        original_lookup, original_client = self._patch_keys()
        self._flags(openrouter=True, paid=False)

        def send(client, target):
            calls.append(target["provider"])
            error = RuntimeError("rate limit")
            error.status_code = 429
            raise error

        try:
            with self.assertRaises(llm_client.RateLimited) as caught:
                llm_client.call_with_fallback(llm_client.DEFAULT_MODEL, send)
        finally:
            llm_client.lookup_key = original_lookup
            llm_client._client = original_client
        self.assertEqual(calls, ["groq"])
        self.assertIn("not a confirmed free model", str(caught.exception))
        attempt = caught.exception.attempts[0]
        self.assertEqual(attempt["provider"], "groq")
        self.assertEqual(attempt["model"], "openai/gpt-oss-120b")
        self.assertEqual(attempt["route_reason"], "groq_primary")
        self.assertEqual(attempt["cost_usd"], "unknown")
        self.assertFalse(attempt["cache_hit"])
        self.assertFalse(attempt["ok"])

    def test_usage_call_preserves_finish_reason_and_output_cap(self) -> None:
        from types import SimpleNamespace

        calls = []
        usage = SimpleNamespace(model_dump=lambda: {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30})
        response = SimpleNamespace(
            choices=[SimpleNamespace(finish_reason="length", message=SimpleNamespace(content="{}", model_extra={}))],
            usage=usage,
            model="openai/gpt-oss-120b",
        )
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=lambda **kwargs: (calls.append(kwargs) or response)
        )))
        original_lookup, original_client = llm_client.lookup_key, llm_client._client
        llm_client.lookup_key = lambda name: ("test-key", "ok")
        llm_client._client = lambda target: client
        self._flags(openrouter=False, paid=False)
        try:
            result = llm_client.ask_llm_usage(
                {"task": "extract"}, "article",
                response_format={"type": "json_object"}, max_completion_tokens=4096,
            )
        finally:
            llm_client.lookup_key, llm_client._client = original_lookup, original_client
        self.assertEqual(result["finish_reason"], "length")
        self.assertEqual(result["usage"]["completion_tokens"], 20)
        self.assertEqual(result["max_completion_tokens"], 4096)
        self.assertEqual(calls[0]["max_completion_tokens"], 4096)
        self.assertEqual(calls[0]["response_format"], {"type": "json_object"})

    def test_provider_errors_preserve_redacted_body_and_actual_parameters(self) -> None:
        from types import SimpleNamespace

        class BadRequestError(Exception):
            status_code = 400
            type = "invalid_request_error"
            code = "unsupported_parameter"
            body = {"error": {"message": "bad parameter", "type": "invalid_request_error", "code": "unsupported_parameter", "api_key": "gsk_secret"}}

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=lambda **kwargs: (_ for _ in ()).throw(BadRequestError("bad request"))
        )))
        original_lookup, original_client = llm_client.lookup_key, llm_client._client
        llm_client.lookup_key = lambda name: ("test-key", "ok")
        llm_client._client = lambda target: client
        self._flags(openrouter=False, paid=False)
        try:
            with self.assertRaises(RuntimeError) as caught:
                llm_client.ask_llm_usage(
                    {"task": "extract"}, "article",
                    response_format={"type": "json_object"}, max_completion_tokens=4096,
                )
        finally:
            llm_client.lookup_key, llm_client._client = original_lookup, original_client
        attempt = caught.exception.attempts[0]
        self.assertEqual(attempt["http_status"], 400)
        self.assertEqual(attempt["error_type"], "invalid_request_error")
        self.assertEqual(attempt["error_code"], "unsupported_parameter")
        self.assertEqual(attempt["error_body"]["error"]["message"], "bad parameter")
        self.assertNotIn("api_key", attempt["error_body"]["error"])
        self.assertEqual(attempt["request_parameters"]["model"], llm_client.DEFAULT_MODEL)
        self.assertEqual(attempt["request_parameters"]["max_completion_tokens"], 4096)

    def test_groq_failure_uses_openrouter_once_when_paid_is_allowed(self) -> None:
        calls: list[str] = []
        original_lookup, original_client = self._patch_keys()
        self._flags(openrouter=True, paid=True)

        def send(client, target):
            calls.append(target["provider"])
            if target["provider"] == "groq":
                error = RuntimeError("rate limit")
                error.status_code = 429
                raise error
            return "openrouter-response"

        try:
            result, target = llm_client.call_with_fallback("openai/gpt-oss-120b", send)
        finally:
            llm_client.lookup_key = original_lookup
            llm_client._client = original_client
        self.assertEqual(calls, ["groq", "openrouter"])
        self.assertEqual(target["provider"], "openrouter")
        self.assertEqual(result, "openrouter-response")

    def test_groq_success_does_not_call_openrouter(self) -> None:
        calls: list[str] = []
        original_lookup, original_client = self._patch_keys()

        def send(client, target):
            calls.append(target["provider"])
            return "from groq"

        try:
            result, target = llm_client.call_with_fallback(llm_client.DEFAULT_MODEL, send)
        finally:
            llm_client.lookup_key = original_lookup
            llm_client._client = original_client
        self.assertEqual(calls, ["groq"])
        self.assertEqual(target["provider"], "groq")
        self.assertEqual(result, "from groq")

    def test_a_free_openrouter_model_does_not_need_paid_mode(self) -> None:
        self._flags(openrouter=True, paid=False)
        model = "nvidia/nemotron-3.5-super-vl:free"
        chain = llm_client.provider_chain(model)
        self.assertEqual(chain[0]["provider"], "openrouter")
        self.assertEqual(chain[0]["models"], [model])
        self._flags(openrouter=False, paid=False)
        self.assertEqual(llm_client.provider_chain(model), [])

    def test_missing_both_keys_names_each_provider(self) -> None:
        self._flags(openrouter=True, paid=True)
        original = llm_client.lookup_key
        llm_client.lookup_key = lambda name: ("", "missing")
        try:
            with self.assertRaises(RuntimeError) as caught:
                llm_client.require_provider_key()
        finally:
            llm_client.lookup_key = original
        message = str(caught.exception)
        self.assertIn("GROQ_API_KEY", message)
        self.assertIn("OPENROUTER_API_KEY", message)


if __name__ == "__main__":
    unittest.main()


class CerebrasProviderTests(unittest.TestCase):
    """FACTTHREAD_PROVIDER=cerebras swaps the primary provider; the default stays Groq."""

    def setUp(self) -> None:
        import os

        self._os = os
        self._saved = {k: os.environ.get(k) for k in ("FACTTHREAD_PROVIDER",)}
        self._flags = (llm_client.ALLOW_OPENROUTER_FALLBACK, llm_client.ALLOW_PAID)
        llm_client.configure_providers(allow_openrouter_fallback=False, allow_paid=False)

    def tearDown(self) -> None:
        for key, value in self._saved.items():
            if value is None:
                self._os.environ.pop(key, None)
            else:
                self._os.environ[key] = value
        llm_client.ALLOW_OPENROUTER_FALLBACK, llm_client.ALLOW_PAID = self._flags

    def test_default_provider_is_unchanged(self) -> None:
        self._os.environ.pop("FACTTHREAD_PROVIDER", None)
        self.assertEqual(llm_client.selected_provider(), "groq")
        self.assertEqual([t["provider"] for t in llm_client.provider_chain(llm_client.DEFAULT_MODEL)], ["groq"])

    def test_cerebras_chain_uses_its_own_url_model_and_key_name(self) -> None:
        self._os.environ["FACTTHREAD_PROVIDER"] = "cerebras"
        chain = llm_client.provider_chain(llm_client.DEFAULT_MODEL)
        self.assertEqual(len(chain), 1)
        self.assertEqual(chain[0]["provider"], "cerebras")
        self.assertEqual(chain[0]["model"], "gpt-oss-120b")
        self.assertEqual(chain[0]["base_url"], "https://api.cerebras.ai/v1")
        self.assertEqual(chain[0]["key_name"], "CEREBRAS_API_KEY")
        self.assertEqual(chain[0]["route_reason"], "cerebras_primary")

    def test_cerebras_never_adds_openrouter_or_paid_routes(self) -> None:
        self._os.environ["FACTTHREAD_PROVIDER"] = "cerebras"
        self.assertFalse(llm_client.ALLOW_PAID)
        self.assertEqual([t["provider"] for t in llm_client.provider_chain(llm_client.DEFAULT_MODEL)], ["cerebras"])

    def test_unknown_provider_is_refused(self) -> None:
        self._os.environ["FACTTHREAD_PROVIDER"] = "openrouter"
        with self.assertRaises(RuntimeError):
            llm_client.provider_chain(llm_client.DEFAULT_MODEL)

    def test_a_missing_cerebras_key_names_the_variable_without_a_key(self) -> None:
        self._os.environ["FACTTHREAD_PROVIDER"] = "cerebras"
        saved = self._os.environ.pop("CEREBRAS_API_KEY", None)
        real_lookup = llm_client.lookup_key
        llm_client.lookup_key = lambda name: ("", "missing")
        try:
            with self.assertRaises(RuntimeError) as ctx:
                llm_client.available_targets(llm_client.DEFAULT_MODEL)
            self.assertIn("CEREBRAS_API_KEY", str(ctx.exception))
        finally:
            llm_client.lookup_key = real_lookup
            if saved is not None:
                self._os.environ["CEREBRAS_API_KEY"] = saved

    def test_era_and_served_check_follow_the_provider(self) -> None:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
        import eval_loaders
        import eval_run

        self.assertEqual(eval_loaders.era_of(["cerebras/gpt-oss-120b"]), "cerebras")
        self._os.environ["FACTTHREAD_PROVIDER"] = "cerebras"
        eval_run._check_served(["cerebras/gpt-oss-120b"])
        with self.assertRaises(SystemExit):
            eval_run._check_served(["groq/openai/gpt-oss-120b"])
        self._os.environ.pop("FACTTHREAD_PROVIDER")
        eval_run._check_served(["groq/openai/gpt-oss-120b"])
        with self.assertRaises(SystemExit):
            eval_run._check_served(["cerebras/gpt-oss-120b"])
