"""Minimal Alpaca REST client (paper trading + market data), stdlib only.

Zero third-party HTTP deps means trivial Lambda packaging. Endpoints are
Alpaca's v2 APIs; verify against https://docs.alpaca.markets if they drift.
"""
from __future__ import annotations

import collections
import datetime as dt
import json
import time
import urllib.error
import urllib.parse
import urllib.request

TRADING_PAPER = "https://paper-api.alpaca.markets"
DATA_BASE = "https://data.alpaca.markets"

REFUSAL_STATUSES = frozenset({400, 401, 403, 404, 405, 415, 422, 429})
RETRY_STATUSES = {429, 500, 502, 503, 504}
RETRY_DELAYS_S = (1, 3)  # waits before the second and third attempts of a read

# Alpaca allows about 200 requests a minute. With ~50 tickers a busy
# rebalance day comes close, so the client paces itself below that and
# waits for room instead of collecting 429s.
REQUESTS_PER_MINUTE = 180


def numeric_code(value):
    """Only bounded positive integer codes may enter private order evidence."""
    if type(value) is int:
        return value if 0 < value < 10**10 else None
    if isinstance(value, str) and 1 <= len(value) <= 10 and value.isascii() and value.isdigit():
        return int(value) or None
    return None


class AlpacaError(RuntimeError):
    def __init__(self, message, status=None, *, submission=False, broker_code=None):
        # Keep broker error bodies out of submission exceptions and logs.
        super().__init__(f"order submission failed (HTTP {status})" if submission else message)
        self.status = status
        self.broker_code = numeric_code(broker_code)
        # An ID collision can indicate an earlier acceptance. Recover it by ID.
        detail = str(message).lower().replace("_", " ").replace("-", " ")
        self.definite_refusal = (
            status in REFUSAL_STATUSES
            and bool(detail.strip()) and not any(word in detail for word in (
                "duplicate", "unique", "already exists", "client order id",
                "timeout", "timed out", "conflict")))


class Alpaca:
    def __init__(self, key_id: str, secret: str,
                 trading_base: str = TRADING_PAPER, data_base: str = DATA_BASE):
        self.key_id, self.secret = key_id, secret
        self.trading_base, self.data_base = trading_base, data_base
        self._sent = collections.deque()  # monotonic times of recent requests

    def _pace(self):
        now = time.monotonic()
        while self._sent and now - self._sent[0] >= 60:
            self._sent.popleft()
        if len(self._sent) >= REQUESTS_PER_MINUTE:
            time.sleep(60 - (now - self._sent[0]))
            self._sent.popleft()
        self._sent.append(time.monotonic())

    # ------------------------------------------------------------ plumbing
    def _request(self, base: str, method: str, path: str,
                 params: dict | None = None, body: dict | None = None, *, before_send=None):
        url = base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(
            url, method=method,
            headers={
                "APCA-API-KEY-ID": self.key_id,
                "APCA-API-SECRET-KEY": self.secret,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            data=json.dumps(body).encode() if body is not None else None,
        )
        # Reads are retried on throttling, server errors and network failures,
        # so one transient blip doesn't cancel a day's batch. Order submission
        # (POST) never is: a blind retry could place a second order, and the
        # executor already recovers lost responses by client order ID.
        attempts = len(RETRY_DELAYS_S) + 1 if method == "GET" else 1
        for attempt in range(attempts):
            last = attempt == attempts - 1
            self._pace()
            if before_send:
                before_send()
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    payload = resp.read().decode()
                return json.loads(payload) if payload else {}
            except urllib.error.HTTPError as exc:
                raw = exc.read()
                if method == "POST":
                    try:
                        error = json.loads(raw)
                    except (UnicodeError, ValueError):
                        error = None
                    if not isinstance(error, dict):
                        error = {}
                    message = error.get("message")
                    raise AlpacaError(message if isinstance(message, str) else "",
                                      exc.code, submission=True, broker_code=error.get("code")) from exc
                detail = raw.decode(errors="replace")[:300]
                if last or exc.code not in RETRY_STATUSES:
                    raise AlpacaError(f"{method} {path} -> HTTP {exc.code}: {detail}",
                                      exc.code) from exc
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                if last:
                    raise
            time.sleep(RETRY_DELAYS_S[attempt])

    # ---------------------------------------------------------- market data
    def daily_bars(self, symbol: str, limit: int = 320,
                   adjustment: str = "all", feed: str = "iex") -> list[dict]:
        """Most recent `limit` completed-or-current daily bars, oldest first."""
        start = (dt.date.today() - dt.timedelta(days=int(limit * 1.9) + 30)).isoformat()
        bars, token = [], None
        while True:
            params = {
                "timeframe": "1Day", "limit": 1000, "adjustment": adjustment,
                "feed": feed, "sort": "asc", "start": start,
            }
            if token:
                params["page_token"] = token
            resp = self._request(self.data_base, "GET",
                                 f"/v2/stocks/{symbol}/bars", params)
            bars += resp.get("bars") or []
            token = resp.get("next_page_token")
            if not token:
                break
        return bars[-limit:]

    # -------------------------------------------------------------- trading
    def clock(self) -> dict:
        return self._request(self.trading_base, "GET", "/v2/clock")

    def calendar(self, start, end):
        return self._request(self.trading_base, "GET", "/v2/calendar", {"start": start, "end": end})

    def open_orders(self):
        orders = self._request(self.trading_base, "GET", "/v2/orders",
                               {"status": "open", "limit": 500})
        if len(orders) >= 500:
            raise AlpacaError("open order response at limit; refusing incomplete reconciliation")
        return orders

    def order(self, order_id):
        return self._request(self.trading_base, "GET", f"/v2/orders/{order_id}")

    def order_by_client_id(self, client_id):
        try:
            order = self._request(self.trading_base, "GET", "/v2/orders:by_client_order_id",
                                  {"client_order_id": client_id})
            if (not isinstance(order, dict) or not order.get("id")
                    or order.get("client_order_id") != client_id):
                raise AlpacaError("invalid order lookup response")
            return order
        except AlpacaError as exc:
            if exc.status == 404:
                return None
            raise

    def trade_at(self, symbol, start, end):
        """Last IEX print inside an inclusive, bounded historical interval."""
        result = self._request(self.data_base, "GET", f"/v2/stocks/{symbol}/trades",
                               {"start": start, "end": end, "sort": "desc", "limit": 1, "feed": "iex"})
        return next(iter(result.get("trades") or []), None)

    def latest_trade(self, symbol):
        return self._request(self.data_base, "GET", f"/v2/stocks/{symbol}/trades/latest",
                             {"feed": "iex"})["trade"]

    def latest_trades(self, symbols) -> dict:
        """{symbol: latest trade} in one request per 100 symbols.

        A symbol with no recent trade is simply absent from the result.
        """
        symbols, trades = sorted(set(symbols)), {}
        for i in range(0, len(symbols), 100):
            chunk = ",".join(symbols[i:i + 100])
            resp = self._request(self.data_base, "GET", "/v2/stocks/trades/latest",
                                 {"symbols": chunk, "feed": "iex"})
            trades.update(resp.get("trades") or {})
        return trades

    def account(self) -> dict:
        return self._request(self.trading_base, "GET", "/v2/account")

    def asset(self, symbol) -> dict:
        return self._request(self.trading_base, "GET", f"/v2/assets/{symbol}")

    def positions(self) -> list[dict]:
        return self._request(self.trading_base, "GET", "/v2/positions")

    def submit_order(self, symbol: str, qty, side: str,
                     client_order_id: str | None = None, *, before_send=None) -> dict:
        body = {
            "symbol": symbol, "qty": str(qty), "side": side,
            "type": "market", "time_in_force": "day",
        }
        if client_order_id:
            body["client_order_id"] = client_order_id
        return self._request(self.trading_base, "POST", "/v2/orders", body=body,
                             before_send=before_send)
