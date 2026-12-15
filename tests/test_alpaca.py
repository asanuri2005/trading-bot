"""Retry behaviour of the stdlib Alpaca client: reads retry, orders never do."""
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "aws" / "src"))
from shared.alpaca import Alpaca, AlpacaError


class Response:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self.body


def http_error(code):
    return urllib.error.HTTPError("https://x", code, "error", {}, io.BytesIO(b"detail"))


class RetryTests(unittest.TestCase):
    def setUp(self):
        self.client = Alpaca("key", "secret")
        sleep = patch("shared.alpaca.time.sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)

    def respond(self, *outcomes):
        """Patch urlopen to raise or return each outcome in turn."""
        calls = []

        def urlopen(request, timeout):
            calls.append(request.get_method())
            outcome = outcomes[len(calls) - 1]
            if isinstance(outcome, Exception):
                raise outcome
            return Response(outcome)

        p = patch("shared.alpaca.urllib.request.urlopen", side_effect=urlopen)
        p.start()
        self.addCleanup(p.stop)
        return calls

    def test_read_retries_a_server_error_then_succeeds(self):
        calls = self.respond(http_error(503), b'{"is_open": true}')
        self.assertEqual(self.client.clock(), {"is_open": True})
        self.assertEqual(len(calls), 2)
        self.sleep.assert_called_once_with(1)

    def test_read_retries_a_network_failure(self):
        calls = self.respond(urllib.error.URLError("reset"), b"{}")
        self.assertEqual(self.client.account(), {})
        self.assertEqual(len(calls), 2)

    def test_cutoff_lookup_limited_to_last_print_before_decision(self):
        with patch.object(self.client, "_request", return_value={"trades": [{"p": 25}]}) as request:
            self.assertEqual(self.client.trade_at("A", "start", "cutoff"), {"p": 25})
        self.assertEqual(request.call_args.args[1:],
                         ("GET", "/v2/stocks/A/trades", dict(start="start", end="cutoff",
                                                            sort="desc", limit=1, feed="iex")))

    def test_read_gives_up_after_three_attempts(self):
        calls = self.respond(http_error(503), http_error(503), http_error(503))
        with self.assertRaises(AlpacaError) as ctx:
            self.client.clock()
        self.assertEqual(ctx.exception.status, 503)
        self.assertEqual(len(calls), 3)

    def test_client_errors_are_not_retried(self):
        calls = self.respond(http_error(404))
        self.assertIsNone(self.client.order_by_client_id("missing"))
        self.assertEqual(len(calls), 1)

    def test_malformed_success_is_not_a_missing_client_id(self):
        for body in (b"", b"null", b"{}", b"[]", b'{"id":"other"}'):
            with self.subTest(body=body):
                self.respond(body)
                with self.assertRaises(AlpacaError):
                    self.client.order_by_client_id("pending")

    def test_order_submission_is_never_retried(self):
        calls = self.respond(http_error(503), b'{"id": "should-not-be-reached"}')
        with self.assertRaises(AlpacaError):
            self.client.submit_order("A", 1, "buy", client_order_id="bot-1")
        self.assertEqual(calls, ["POST"])
        self.sleep.assert_not_called()

    def test_post_requires_readable_refusal_and_preserves_duplicate_uncertainty(self):
        for body, definite in ((b'{"message":"invalid qty"}', True), (b"", False),
                               (b'{"message":"client_order_id must be unique"}', False),
                               (b'{"message":', False), (b"{}", False)):
            with self.subTest(body=body):
                error = urllib.error.HTTPError("https://x", 422, "error", {}, io.BytesIO(body))
                calls = self.respond(error)
                with self.assertRaises(AlpacaError) as raised:
                    self.client.submit_order("A", 1, "buy", "bot-1")
                self.assertEqual(raised.exception.definite_refusal, definite)
                self.assertNotIn("invalid qty", str(raised.exception))
                self.assertEqual(calls, ["POST"])


    def test_only_numeric_refusal_code_survives_transport(self):
        import json
        for raw, expected in [(40310000, 40310000), ("40310001", 40310001),
                              (True, None), (-8, None), (1.5, None), ("hidden", None),
                              ("9" * 80, None), (None, None)]:
            body = json.dumps({"message": "private account detail", "code": raw}).encode()
            self.respond(urllib.error.HTTPError("https://x", 403, "error", {}, io.BytesIO(body)))
            with self.assertRaises(AlpacaError) as raised:
                self.client.submit_order("A", 1, "buy", "client")
            self.assertTrue(raised.exception.definite_refusal)
            self.assertEqual(raised.exception.broker_code, expected)
            self.assertNotIn("private", str(raised.exception))
            self.assertNotIn("403100", str(raised.exception))


class PacingTests(unittest.TestCase):
    def test_waits_when_a_minute_holds_the_limit(self):
        from shared import alpaca
        client = Alpaca("key", "secret")
        clock = [1000.0]
        monotonic = patch("shared.alpaca.time.monotonic", side_effect=lambda: clock[0])
        with monotonic, patch("shared.alpaca.time.sleep") as sleep:
            for _ in range(alpaca.REQUESTS_PER_MINUTE):
                client._pace()
                clock[0] += 0.1
            sleep.assert_not_called()
            client._pace()  # one over the limit inside the same minute
        waited = sleep.call_args[0][0]
        self.assertAlmostEqual(waited, 60 - alpaca.REQUESTS_PER_MINUTE * 0.1)


if __name__ == "__main__":
    unittest.main()
