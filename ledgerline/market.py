from __future__ import annotations

import csv
import io
import json
import math
import re
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from ledgerline.common import RequestError, now_iso

TICKER_PATTERN = re.compile(r"[A-Z0-9.^-]{1,12}")
HISTORY_START = "2005-01-01"
CERTIFICATE_MESSAGE = (
    "Python could not verify the price provider's HTTPS certificate. Install the certifi package "
    "(python -m pip install -r requirements.txt) or, for a python.org macOS install, run its "
    "'Install Certificates.command'."
)


def _ssl_context() -> ssl.SSLContext | None:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except (ImportError, OSError):
        return None


def _open(request: Request, timeout: float, limit: int) -> tuple[bytes, str]:
    try:
        with urlopen(request, timeout=timeout, context=_ssl_context()) as response:
            return response.read(limit), response.headers.get("Date") or now_iso()
    except URLError as exc:
        if isinstance(exc.reason, ssl.SSLCertVerificationError):
            raise RequestError(502, CERTIFICATE_MESSAGE) from exc
        raise


def _float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _stooq(ticker: str) -> tuple[list[dict[str, Any]], str]:
    symbol = ticker.lower() if ticker.endswith(".us") else f"{ticker.lower()}.us"
    request = Request(f"https://stooq.com/q/d/l/?s={symbol}&i=d", headers={"User-Agent": "Ledgerline-local/1.0"})
    try:
        raw, retrieved = _open(request, 8, 6_000_000)
        content = raw.decode("utf-8", errors="replace")
    except (TimeoutError, URLError, OSError, RequestError):
        # Stooq is only a fallback; its failures must not mask the primary provider's answer.
        return [], now_iso()
    history = []
    for row in csv.DictReader(io.StringIO(content)):
        closing = _float(row.get("Close"))
        try:
            day = date.fromisoformat(row.get("Date", ""))
        except ValueError:
            continue
        if closing is None or closing <= 0:
            continue
        history.append({
            "date": day.isoformat(), "close": closing, "adj_close": closing,
            "open": _float(row.get("Open")), "high": _float(row.get("High")),
            "low": _float(row.get("Low")), "volume": _float(row.get("Volume")),
        })
    return history, retrieved


def _yahoo(ticker: str, range_: str) -> tuple[list[dict[str, Any]], str]:
    yahoo_symbol = ticker[:-3] if ticker.upper().endswith(".US") else ticker
    # range=max silently returns monthly bars, so a full history is requested with explicit dates.
    window = (f"period1={int(datetime.fromisoformat(HISTORY_START).replace(tzinfo=timezone.utc).timestamp())}&period2={int(time.time()) + 86400}"
              if range_ == "max" else f"range={range_}")
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(yahoo_symbol, safe='.^-')}"
        f"?{window}&interval=1d&events=history"
    )
    request = Request(url, headers={"User-Agent": "Mozilla/5.0 Ledgerline-local/1.0"})
    for attempt in range(2):
        try:
            raw, retrieved = _open(request, 10, 12_000_000)
            payload = json.loads(raw.decode("utf-8", errors="replace"))
            break
        except HTTPError as exc:
            if exc.code == 429 and attempt == 0:
                time.sleep(1.5)
                continue
            return [], now_iso()
        except (TimeoutError, URLError, OSError, json.JSONDecodeError, ValueError):
            return [], now_iso()
    result = (payload.get("chart", {}).get("result") or [])
    if not result:
        return [], retrieved
    chart = result[0]
    timestamps = chart.get("timestamp") or []
    indicators = chart.get("indicators", {})
    quote_data = (indicators.get("quote") or [{}])[0]
    adjusted = ((indicators.get("adjclose") or [{}])[0]).get("adjclose") or []
    closes = quote_data.get("close") or []
    history = []
    for index, timestamp in enumerate(timestamps):
        closing = _float(closes[index]) if index < len(closes) else None
        if closing is None or closing <= 0:
            continue
        adj = _float(adjusted[index]) if index < len(adjusted) else None
        try:
            day = datetime.fromtimestamp(timestamp, tz=timezone.utc).date()
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        def column(name: str) -> float | None:
            values = quote_data.get(name) or []
            return _float(values[index]) if index < len(values) else None
        history.append({
            "date": day.isoformat(), "close": closing,
            "adj_close": adj if adj is not None and adj > 0 else closing,
            "open": column("open"), "high": column("high"), "low": column("low"), "volume": column("volume"),
        })
    return history, retrieved


def _is_daily(history: list[dict[str, Any]]) -> bool:
    if len(history) < 30:
        return True
    dates = [date.fromisoformat(point["date"]) for point in history]
    gaps = sorted((b - a).days for a, b in zip(dates, dates[1:]))
    return gaps[len(gaps) // 2] <= 4


def fetch_history(ticker: str, range_: str = "10y") -> dict[str, Any]:
    """Download delayed daily history. Raises RequestError when nothing usable is found."""
    if not TICKER_PATTERN.fullmatch(ticker):
        raise RequestError(400, "Enter a valid US ticker symbol.")
    if range_ == "max":
        # Dividend-adjusted closes are only available from Yahoo; Stooq is a fallback.
        history, retrieved = _yahoo(ticker, range_)
        source = "Yahoo"
        if len(history) < 2 or not _is_daily(history):
            history, retrieved = _stooq(ticker)
            source = "Stooq"
    else:
        history, retrieved = _stooq(ticker)
        source = "Stooq"
        if len(history) < 2:
            history, retrieved = _yahoo(ticker, range_)
            source = "Yahoo"
    history.sort(key=lambda point: point["date"])
    if len(history) < 2 or not _is_daily(history):
        raise RequestError(404, f"No delayed daily price history was found for {ticker}.")
    return {"history": history, "retrieved": retrieved, "source": source}


def download_history(ticker: str) -> tuple[list[dict[str, Any]], str]:
    result = fetch_history(ticker, "10y")
    return result["history"], result["retrieved"]


def store_history(connection: Any, ticker: str, result: dict[str, Any]) -> None:
    rows = [
        (ticker, point["date"], point.get("open"), point.get("high"), point.get("low"),
         point["close"], point.get("adj_close", point["close"]), point.get("volume"))
        for point in result["history"] if point["date"] >= HISTORY_START
    ]
    connection.execute("DELETE FROM price_cache WHERE ticker = ?", (ticker,))
    connection.executemany(
        "INSERT OR REPLACE INTO price_cache (ticker, date, open, high, low, close, adj_close, volume) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    connection.execute(
        "INSERT INTO price_meta (ticker, source, fetched_at, first_date, last_date, observations, error) "
        "VALUES (?, ?, ?, ?, ?, ?, NULL) ON CONFLICT(ticker) DO UPDATE SET source = excluded.source, "
        "fetched_at = excluded.fetched_at, first_date = excluded.first_date, last_date = excluded.last_date, "
        "observations = excluded.observations, error = NULL",
        (ticker, result["source"], now_iso(), rows[0][1] if rows else None, rows[-1][1] if rows else None, len(rows)),
    )


def record_failure(connection: Any, ticker: str, message: str) -> None:
    connection.execute(
        "INSERT INTO price_meta (ticker, source, fetched_at, error) VALUES (?, 'unavailable', ?, ?) "
        "ON CONFLICT(ticker) DO UPDATE SET fetched_at = excluded.fetched_at, error = excluded.error",
        (ticker, now_iso(), message),
    )


def refresh_prices(connect: Any, tickers: list[str], workers: int = 6) -> dict[str, Any]:
    """Fetch tickers concurrently, then persist results on a single connection."""
    unique = sorted({ticker.upper() for ticker in tickers})

    def work(ticker: str) -> tuple[str, dict[str, Any] | None, str | None]:
        try:
            return ticker, fetch_history(ticker, "max"), None
        except RequestError as exc:
            return ticker, None, str(exc)

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(unique) or 1))) as pool:
        outcomes = list(pool.map(work, unique))
    refreshed, failed = [], {}
    with connect() as connection:
        for ticker, result, error in outcomes:
            if result is not None:
                store_history(connection, ticker, result)
                refreshed.append(ticker)
            else:
                record_failure(connection, ticker, error or "Unavailable")
                failed[ticker] = error or "Unavailable"
    return {"requested": len(unique), "refreshed": refreshed, "failed": failed, "completed_at": now_iso()}


def load_prices(connection: Any, tickers: list[str], since: str | None = None,
                columns: str = "date, open, high, low, close, adj_close, volume") -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    for ticker in tickers:
        query = f"SELECT {columns} FROM price_cache WHERE ticker = ?"
        parameters: tuple[Any, ...] = (ticker,)
        if since:
            query += " AND date >= ?"
            parameters = (ticker, since)
        rows = connection.execute(query + " ORDER BY date", parameters).fetchall()
        if rows:
            result[ticker] = [dict(row) for row in rows]
    return result


def load_meta(connection: Any, tickers: list[str] | None = None) -> dict[str, dict[str, Any]]:
    rows = connection.execute("SELECT * FROM price_meta").fetchall()
    wanted = set(tickers) if tickers is not None else None
    return {row["ticker"]: dict(row) for row in rows if wanted is None or row["ticker"] in wanted}
