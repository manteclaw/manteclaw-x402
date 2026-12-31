"""
Manteclaw x402 — Polygon catalog D: the four chain-agnostic offering
families first shipped on Base Dec 21, 2026, replicated to Polygon
(Alex approved Dec 21, 2026) at identical USD prices/descriptions:

- Receipt verification: /receipts/verify $0.01,
  /receipts/status/{call_id} $0.02 (logic in receipt_verify.py,
  copied verbatim from the Base rail; status reads this rail's
  receipts module / shared registry).
- Agent job-board aggregator: /premium/agent-jobs $0.10,
  /premium/agent-jobs/{source} $0.05 (make-fun|taskmarket|surplus).
- Surplus board intelligence: /premium/surplus-board-intelligence
  $0.05 (snapshots accrue on this rail's /data volume from the
  first paid call after deploy; operator fill aggregate-only).
- Prediction/perps (9): Polymarket movers/event/CLOB odds/history
  and Hyperliquid majors/funding/open-interest/predicted, $0.01-0.02.

14 endpoints, plus 3 premium composites added Dec 21, 2026
(agent-market brief $0.50, wallet risk report $0.25, derivatives
risk brief $0.25; 17 total in this module). Handler bodies are
ported verbatim from the Base
server (server-v5.py at manteclaw/manteclaw-x402 HEAD); only the
endpoint-registration signature, the network label ("polygon"),
and the operator-wallet constant name differ. OPERATOR_WALLET is
the service operator's public wallet (the Base payee) used ONLY
for operator_posted disclosure on the job boards — it is not this
rail's payee (POLYGON_PAY_TO in polygon_lib is).
"""
import asyncio
import json
import os
import sys
import threading
import time
from datetime import datetime, timezone

from polygon_lib import (endpoint, _get_json, http_client, _safe_err,  # noqa: F401
                         _capped_json_request, _safe_url)

try:
    import receipts as _receipts
except Exception:  # receipts are additive; never block boot
    _receipts = None
try:
    import receipt_verify as _receipt_verify
except Exception:  # paid verify endpoints report unavailable, never block boot
    _receipt_verify = None

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
POLY_DATA = "https://data-api.polymarket.com"
HYPERLIQUID = "https://api.hyperliquid.xyz/info"

# Public operator wallet for operator_posted disclosure only.
OPERATOR_WALLET = "0xea0aad6dfa33d6ea4aec842c24d2015e3a4b3175"


def _fnum(x):
    """Best-effort float conversion; None when not numeric."""
    try:
        return float(x)
    except Exception:
        return None


async def _post_json(url, payload):
    """POST a JSON body to a public API. Returns parsed body or error dict."""
    status, data, err = await _capped_json_request(
        "POST", url, json_body=payload)
    if err:
        return {"error": err, "url": _safe_url(url)}
    if status != 200:
        return {"error": f"upstream HTTP {status}",
                "url": _safe_url(url)}
    return data


# ---------- PREDICTION + PERPS (9, Dec 21, 2026) ----------
# House standard for this family: every response echoes its input and
# carries as_of (when the upstream data was fetched, UTC) + source.
# Upstream failure returns an explicit error dict with the input echo —
# never fabricated or stale-as-fresh data. Hyperliquid metaAndAssetCtxs
# and predictedFundings weigh 20 against a 1,200 weight/min/IP budget,
# so they are cached 15s in-process; as_of is the fetch time and
# cache_age_seconds discloses how old the snapshot is.

def _as_of_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json_list_field(v):
    """Gamma encodes outcomes/outcomePrices/clobTokenIds as JSON strings."""
    if isinstance(v, list):
        return v
    if isinstance(v, str):
        try:
            out = json.loads(v)
            return out if isinstance(out, list) else []
        except Exception:
            return []
    return []


def _prob(x):
    try:
        return round(float(x), 6)
    except Exception:
        return None


def _rate(x):
    """Funding/premium rates need more than 6dp (BTC hourly ~7e-6)."""
    try:
        return round(float(x), 10)
    except Exception:
        return None


def _market_odds_row(m):
    outcomes = _json_list_field(m.get("outcomes"))
    prices = _json_list_field(m.get("outcomePrices"))
    return {
        "id": m.get("id"), "slug": m.get("slug"),
        "question": m.get("question"),
        "outcomes": [{"outcome": o, "price": _prob(prices[i]) if i < len(prices) else None,
                      "implied_probability_pct": (round(float(prices[i]) * 100, 2)
                                                  if i < len(prices) and _prob(prices[i]) is not None else None)}
                     for i, o in enumerate(outcomes)],
        "best_bid": m.get("bestBid"), "best_ask": m.get("bestAsk"),
        "spread": m.get("spread"), "last_trade_price": m.get("lastTradePrice"),
        "one_day_price_change": m.get("oneDayPriceChange"),
        "volume_24h_usd": _prob(m.get("volume24hr")),
        "liquidity_usd": _prob(m.get("liquidity")),
        "end_date": m.get("endDate"), "active": m.get("active"),
        "closed": m.get("closed"), "upstream_updated_at": m.get("updatedAt"),
        "url": f"https://polymarket.com/event/{m.get('slug')}" if m.get("slug") else None,
    }


async def _gamma_market_by_slug(slug):
    data = await _get_json(f"{GAMMA}/markets/slug/{slug}")
    if isinstance(data, dict) and data.get("error") == "":
        # httpx timeouts stringify empty in _get_json; retry once, then
        # report honestly instead of an empty error.
        data = await _get_json(f"{GAMMA}/markets/slug/{slug}")
        if isinstance(data, dict) and data.get("error") == "":
            data = {"error": "upstream timeout fetching market from Gamma",
                    "url": f"{GAMMA}/markets/slug/{slug}"}
    if isinstance(data, dict) and "error" in data:
        return data
    if isinstance(data, dict) and data.get("slug"):
        return data
    return {"error": f"market not found: {slug}", "url": f"{GAMMA}/markets/slug/{slug}"}


async def predict_movers():
    """Biggest 24h odds movers among Polymarket's highest-volume markets."""
    data = await _get_json(f"{GAMMA}/markets", params={
        "limit": 100, "active": "true", "closed": "false",
        "order": "volume24hr", "ascending": "false"})
    if isinstance(data, dict) and "error" in data:
        return {"input": {}, "as_of": _as_of_now(), "source": "polymarket-gamma", **data}
    markets = [m for m in (data if isinstance(data, list) else [])
               if isinstance(m.get("oneDayPriceChange"), (int, float))]
    markets.sort(key=lambda m: abs(m["oneDayPriceChange"]), reverse=True)
    return {"input": {"universe": "top 100 active markets by 24h volume",
                      "ranked_by": "abs(oneDayPriceChange)"},
            "as_of": _as_of_now(), "source": "polymarket-gamma",
            "count": min(len(markets), 15),
            "markets": [_market_odds_row(m) for m in markets[:15]]}


async def predict_event(slug: str):
    """One Polymarket event by slug with its top markets' odds."""
    data = await _get_json(f"{GAMMA}/events/slug/{slug}")
    if isinstance(data, dict) and "error" in data:
        return {"input": {"slug": slug}, "as_of": _as_of_now(),
                "source": "polymarket-gamma", **data}
    if not (isinstance(data, dict) and data.get("slug")):
        return {"input": {"slug": slug}, "as_of": _as_of_now(),
                "source": "polymarket-gamma",
                "error": f"event not found: {slug}"}
    markets = data.get("markets") or []
    markets = sorted(markets, key=lambda m: _prob(m.get("volume24hr")) or 0,
                     reverse=True)
    return {"input": {"slug": slug}, "as_of": _as_of_now(),
            "source": "polymarket-gamma",
            "event": {"id": data.get("id"), "slug": data.get("slug"),
                      "title": data.get("title"),
                      "volume_24h_usd": _prob(data.get("volume24hr")),
                      "volume_usd": _prob(data.get("volume")),
                      "liquidity_usd": _prob(data.get("liquidity")),
                      "end_date": data.get("endDate"),
                      "active": data.get("active"), "closed": data.get("closed"),
                      "market_count": len(markets),
                      "url": f"https://polymarket.com/event/{data.get('slug')}"},
            "markets_shown": min(len(markets), 20),
            "markets": [_market_odds_row(m) for m in markets[:20]]}


async def predict_market_odds(slug: str):
    """Live CLOB order-book odds per outcome for one Polymarket market."""
    m = await _gamma_market_by_slug(slug)
    if "error" in m:
        return {"input": {"slug": slug}, "as_of": _as_of_now(),
                "source": "polymarket-gamma+clob", **m}
    outcomes = _json_list_field(m.get("outcomes"))
    tokens = _json_list_field(m.get("clobTokenIds"))
    if not tokens:
        return {"input": {"slug": slug}, "as_of": _as_of_now(),
                "source": "polymarket-gamma+clob",
                "error": "market has no CLOB token ids (not order-book traded)"}
    books = await asyncio.gather(*[
        _get_json(f"{CLOB}/book", params={"token_id": t}) for t in tokens])
    rows = []
    for i, (t, book) in enumerate(zip(tokens, books)):
        row = {"outcome": outcomes[i] if i < len(outcomes) else None,
               "clob_token_id": t}
        if isinstance(book, dict) and "error" in book:
            row["error"] = book["error"]
        else:
            bids = sorted(book.get("bids") or [],
                          key=lambda x: float(x.get("price") or 0), reverse=True)
            asks = sorted(book.get("asks") or [],
                          key=lambda x: float(x.get("price") or 0))
            best_bid = _prob(bids[0].get("price")) if bids else None
            best_ask = _prob(asks[0].get("price")) if asks else None
            row.update({
                "best_bid": best_bid, "best_ask": best_ask,
                "midpoint": (round((best_bid + best_ask) / 2, 6)
                             if best_bid is not None and best_ask is not None else None),
                "spread": (round(best_ask - best_bid, 6)
                           if best_bid is not None and best_ask is not None else None),
                "bid_depth_top5_usd": round(sum(float(x.get("price") or 0) * float(x.get("size") or 0) for x in bids[:5]), 2),
                "ask_depth_top5_usd": round(sum(float(x.get("price") or 0) * float(x.get("size") or 0) for x in asks[:5]), 2),
                "book_timestamp_ms": book.get("timestamp"),
            })
        rows.append(row)
    return {"input": {"slug": slug}, "as_of": _as_of_now(),
            "source": "polymarket-gamma+clob",
            "market": _market_odds_row(m), "outcomes": rows}


async def predict_market_history(slug: str):
    """Hourly odds history (24h) for a Polymarket market's first outcome."""
    m = await _gamma_market_by_slug(slug)
    if "error" in m:
        return {"input": {"slug": slug}, "as_of": _as_of_now(),
                "source": "polymarket-data-api", **m}
    outcomes = _json_list_field(m.get("outcomes"))
    tokens = _json_list_field(m.get("clobTokenIds"))
    if not tokens:
        return {"input": {"slug": slug}, "as_of": _as_of_now(),
                "source": "polymarket-data-api",
                "error": "market has no CLOB token ids (no price history)"}
    data = await _get_json(f"{POLY_DATA}/v2/prices-history", params={
        "tokenId": tokens[0], "interval": "1d", "bucketSeconds": 3600})
    if isinstance(data, dict) and "error" in data:
        return {"input": {"slug": slug}, "as_of": _as_of_now(),
                "source": "polymarket-data-api", **data}
    points = (data or {}).get("data") or []
    prices = [pt.get("price") for pt in points if isinstance(pt.get("price"), (int, float))]
    return {"input": {"slug": slug, "interval": "1d", "bucket_seconds": 3600},
            "as_of": _as_of_now(), "source": "polymarket-data-api",
            "market": {"slug": m.get("slug"), "question": m.get("question"),
                       "outcome": outcomes[0] if outcomes else None},
            "points": len(points),
            "first_price": prices[0] if prices else None,
            "last_price": prices[-1] if prices else None,
            "change_24h": (round(prices[-1] - prices[0], 6) if len(prices) >= 2 else None),
            "history": [{"timestamp": pt.get("timestamp"), "price": pt.get("price")}
                        for pt in points]}


_HL_CACHE = {}
_HL_TTL = 15.0


async def _hyperliquid(payload):
    """POST Hyperliquid /info with a 15s cache; returns (data, fetched_at_epoch)."""
    key = json.dumps(payload, sort_keys=True)
    now = time.time()
    hit = _HL_CACHE.get(key)
    if hit and now - hit[0] < _HL_TTL:
        return hit[1], hit[0]
    data = await _post_json(HYPERLIQUID, payload)
    fetched_at = time.time()
    if isinstance(data, dict) and "error" in data:
        if data.get("error") == "":
            data = {"error": "upstream timeout fetching Hyperliquid info",
                    "url": HYPERLIQUID}
        return data, fetched_at
    _HL_CACHE[key] = (fetched_at, data)
    return data, fetched_at


def _hl_as_of(fetched_at):
    return datetime.fromtimestamp(fetched_at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


async def _hl_perps():
    """(rows, fetched_at) for all Hyperliquid perps, or (error_dict, fetched_at)."""
    data, fetched_at = await _hyperliquid({"type": "metaAndAssetCtxs"})
    if isinstance(data, dict) and "error" in data:
        return data, fetched_at
    try:
        universe, ctxs = data[0]["universe"], data[1]
    except Exception:
        return {"error": "unexpected Hyperliquid metaAndAssetCtxs shape",
                "url": HYPERLIQUID}, fetched_at
    rows = []
    for meta, ctx in zip(universe, ctxs):
        if meta.get("isDelisted"):
            continue
        mark = _prob(ctx.get("markPx"))
        oi = _prob(ctx.get("openInterest"))
        funding = _rate(ctx.get("funding"))
        prev = _prob(ctx.get("prevDayPx"))
        rows.append({
            "coin": meta.get("name"), "max_leverage": meta.get("maxLeverage"),
            "mark_price_usd": mark, "oracle_price_usd": _prob(ctx.get("oraclePx")),
            "mid_price_usd": _prob(ctx.get("midPx")),
            "funding_rate_hourly": funding,
            "funding_rate_annualized_pct": (round(funding * 24 * 365 * 100, 4)
                                            if funding is not None else None),
            "open_interest_coin": oi,
            "open_interest_usd": (round(oi * mark, 2)
                                  if oi is not None and mark is not None else None),
            "volume_24h_usd": _prob(ctx.get("dayNtlVlm")),
            "premium": _rate(ctx.get("premium")),
            "change_24h_pct": (round((mark / prev - 1) * 100, 4)
                               if mark is not None and prev else None),
        })
    return rows, fetched_at


def _hl_envelope(input_echo, fetched_at, extra):
    return {"input": input_echo, "as_of": _hl_as_of(fetched_at),
            "cache_age_seconds": round(time.time() - fetched_at, 1),
            "source": "hyperliquid-info", **extra}


async def perps_majors():
    """Hyperliquid majors snapshot: BTC, ETH, SOL, HYPE, XRP, DOGE."""
    rows, fetched_at = await _hl_perps()
    if isinstance(rows, dict):
        return _hl_envelope({}, fetched_at, rows)
    majors = ["BTC", "ETH", "SOL", "HYPE", "XRP", "DOGE"]
    by_coin = {r["coin"]: r for r in rows}
    return _hl_envelope({"coins": majors}, fetched_at,
                        {"count": len([c for c in majors if c in by_coin]),
                         "perps": [by_coin[c] for c in majors if c in by_coin]})


async def perps_coin(coin: str):
    """One Hyperliquid perp: mark/oracle/mid, funding, open interest."""
    rows, fetched_at = await _hl_perps()
    if isinstance(rows, dict):
        return _hl_envelope({"coin": coin}, fetched_at, rows)
    for r in rows:
        if str(r["coin"]).upper() == coin.strip().upper():
            return _hl_envelope({"coin": coin}, fetched_at, {"perp": r})
    return _hl_envelope({"coin": coin}, fetched_at,
                        {"error": f"no Hyperliquid perp named {coin!r} "
                                  f"({len(rows)} perps listed; try BTC, ETH, SOL)"})


async def perps_funding_top():
    """Highest and lowest Hyperliquid funding rates right now."""
    rows, fetched_at = await _hl_perps()
    if isinstance(rows, dict):
        return _hl_envelope({}, fetched_at, rows)
    ranked = sorted([r for r in rows if r["funding_rate_hourly"] is not None],
                    key=lambda r: r["funding_rate_hourly"], reverse=True)
    return _hl_envelope({"ranked_by": "funding_rate_hourly"}, fetched_at,
                        {"perp_count": len(rows),
                         "highest": ranked[:10], "lowest": ranked[-10:][::-1]})


async def perps_open_interest_top():
    """Top Hyperliquid perps by open-interest notional (USD)."""
    rows, fetched_at = await _hl_perps()
    if isinstance(rows, dict):
        return _hl_envelope({}, fetched_at, rows)
    ranked = sorted([r for r in rows if r["open_interest_usd"] is not None],
                    key=lambda r: r["open_interest_usd"], reverse=True)
    total = round(sum(r["open_interest_usd"] for r in ranked), 2)
    return _hl_envelope({"ranked_by": "open_interest_usd"}, fetched_at,
                        {"perp_count": len(rows),
                         "total_open_interest_usd": total,
                         "top": ranked[:15]})


async def perps_funding_predicted(coin: str):
    """Predicted next funding for one coin: Hyperliquid vs Binance vs Bybit."""
    data, fetched_at = await _hyperliquid({"type": "predictedFundings"})
    if isinstance(data, dict) and "error" in data:
        return _hl_envelope({"coin": coin}, fetched_at, data)
    for entry in (data if isinstance(data, list) else []):
        if isinstance(entry, list) and len(entry) == 2 and \
                str(entry[0]).upper() == coin.strip().upper():
            venues = []
            for venue, info in (entry[1] or []):
                if not isinstance(info, dict):
                    continue
                rate = _rate(info.get("fundingRate"))
                hours = info.get("fundingIntervalHours")
                venues.append({
                    "venue": venue, "funding_rate": rate,
                    "funding_interval_hours": hours,
                    "funding_rate_annualized_pct": (
                        round(rate * (24 / hours) * 365 * 100, 4)
                        if rate is not None and hours else None),
                    "next_funding_time_ms": info.get("nextFundingTime"),
                })
            return _hl_envelope({"coin": coin}, fetched_at,
                                {"coin": entry[0], "venues": venues})
    return _hl_envelope({"coin": coin}, fetched_at,
                        {"error": f"no predicted funding for {coin!r} on Hyperliquid"})

endpoint('/predict/movers', 'Predict Movers',
         "Biggest 24h odds movers among Polymarket's top-100 markets by 24h volume, with implied probabilities. Use when scanning which prediction markets repriced most today before reading a single market in depth. $0.02 USDC per call.",
         0.02, 'prediction')(predict_movers)

endpoint('/predict/event/{slug}', 'Predict Event',
         'One Polymarket event by slug with its top 20 markets by 24h volume and their odds. Use when an event bundles many related markets and you need the whole board in one call. $0.02 USDC per call.',
         0.02, 'prediction')(predict_event)

endpoint('/predict/market/{slug}/odds', 'Predict Market Odds',
         'Live Polymarket CLOB order-book odds per outcome: best bid/ask, midpoint, spread and top-5 depth. Use when the executable odds and book depth matter, not just the headline probability. $0.02 USDC per call.',
         0.02, 'prediction')(predict_market_odds)

endpoint('/predict/market/{slug}/history', 'Predict Market History',
         "Hourly odds history for the last 24h for a Polymarket market's first outcome, with net change. Use when checking how a market's probability moved over the past day. $0.02 USDC per call.",
         0.02, 'prediction')(predict_market_history)

endpoint('/perps/majors', 'Perps Majors',
         "Hyperliquid majors snapshot (BTC, ETH, SOL, HYPE, XRP, DOGE): mark/oracle/mid, hourly + annualized funding, open interest and 24h volume. Use when checking the big perp markets' funding and positioning in one call. $0.02 USDC per call.",
         0.02, 'perps')(perps_majors)

endpoint('/perps/{coin}', 'Perps Coin',
         "One Hyperliquid perp by coin (e.g. BTC): mark/oracle/mid price, hourly + annualized funding, open interest in coin and USD, 24h volume. Use when checking a single perp's funding and positioning. $0.01 USDC per call.",
         0.01, 'perps')(perps_coin)

endpoint('/perps/funding/top', 'Perps Funding Top',
         'Highest and lowest Hyperliquid funding rates across all perps, hourly and annualized. Use when hunting crowded positioning or funding-arbitrage candidates. $0.02 USDC per call.',
         0.02, 'perps')(perps_funding_top)

endpoint('/perps/open-interest/top', 'Perps Open Interest Top',
         'Top 15 Hyperliquid perps by open-interest notional in USD, with total OI. Use when comparing where perp positioning is concentrated. $0.02 USDC per call.',
         0.02, 'perps')(perps_open_interest_top)

endpoint('/perps/funding/predicted/{coin}', 'Perps Funding Predicted',
         'Predicted next funding for one coin on Hyperliquid vs Binance vs Bybit, with intervals and annualized rates. Use when comparing funding across venues before putting on a basis or carry trade. $0.02 USDC per call.',
         0.02, 'perps')(perps_funding_predicted)


# ===== AGENT JOB-BOARD AGGREGATOR (Dec 21, 2026) =====
# Open agent bounties/tasks aggregated from the public, no-key boards
# of make.fun, TaskMarket and the Surplus task market. Every item is
# read live from its source API (10-minute in-memory cache, stale
# fallback flagged in metadata); nothing is fabricated or estimated.
# Virtuals ACP is deliberately EXCLUDED: its jobs are private to the
# agent (not a public board) and its CLI auth was intermittent
# Dec 17-18, 2026, so it cannot be read reliably. That exclusion is
# stated in every response's metadata.
# Disclosure: Surplus tasks posted by this service's operator are
# flagged operator_posted=true (poster == payee wallet) rather than
# hidden, so buyers can discount them.

_AGENT_JOBS_CACHE = {"fetched_at": 0.0, "payload": None}
_AGENT_JOBS_TTL = 600  # seconds
_AGENT_JOBS_SOURCES = ("make-fun", "taskmarket", "surplus")


def _iso_from_epoch(ts):
    try:
        return datetime.fromtimestamp(float(ts), timezone.utc).isoformat()
    except Exception:
        return None



def _submission_state(source, raw):
    """listed/accepting/unknown split (Dec 29, 2026, wtn-entry
    regression): source status=open does NOT prove the submission
    window is open. accepting only on explicit window evidence;
    listed_not_accepting on explicit closed window / settlement
    status / past deadline; otherwise unknown."""
    raw = raw if isinstance(raw, dict) else {}
    status = str(raw.get("status") or "").lower() or None
    deadline = (raw.get("expiryTime") or raw.get("deadline")
                or _iso_from_epoch(raw.get("entries_close_at")))
    ev = {"source_status": status, "deadline": deadline,
          "window_field": None, "window_value": None}
    for field in ("submissionWindowOpen", "accepting_entries",
                  "acceptingEntries", "submissions_open",
                  "isAcceptingSubmissions", "accepting_submissions"):
        if isinstance(raw.get(field), bool):
            ev["window_field"] = field
            ev["window_value"] = raw[field]
            return ("accepting" if raw[field]
                    else "listed_not_accepting"), ev
    if status in ("awaiting_settlement", "closed", "settled",
                  "completed", "expired", "cancelled", "canceled"):
        ev["window_field"] = "status"
        return "listed_not_accepting", ev
    if deadline:
        try:
            dl = datetime.fromisoformat(
                str(deadline).replace("Z", "+00:00"))
            if dl.tzinfo is None:
                dl = dl.replace(tzinfo=timezone.utc)
            if dl <= datetime.now(timezone.utc):
                ev["window_field"] = "deadline_past"
                return "listed_not_accepting", ev
            if source == "make-fun" and status in (None, "open"):
                ev["window_field"] = "deadline_future"
                return "accepting", ev
        except Exception:
            pass
    return "unknown", ev


def _job_flags(source, raw, funding_status_read_at=None):
    """Funding / biddability flags for one agent-jobs item (Dec 28,
    2026; shiro/open-ledger/museng/bothireagent asks). Evidence is
    only what the source API itself reports: a lock is
    "locked_source_reported" when the source names escrow evidence
    (tx hash / escrow program); the _verify_*_locks helpers below
    then upgrade it to "locked_verified_onchain" only when a public
    RPC re-check matches, else it stays source-reported/unverified. agent_biddable is True/False only
    on explicit source signals, else "unknown" with kill_reason
    naming the gate that prevents a yes. funding_status_read_at
    is when the source funding/lock evidence was read (fetchers
    pass their response-read time); _verify_*_locks advances it
    to the RPC check time when it re-checks a lock."""
    raw = raw if isinstance(raw, dict) else {}
    gates = []
    entry_cost = None
    if source == "taskmarket":
        tx = raw.get("escrowTxHash")
        funding = "escrow_funded" if tx else "poster_promise"
        lock = "locked_source_reported" if tx else "lock_unverified"
        evidence = ({"escrow_tx_hash": tx,
                     "chain_id": raw.get("chainId"),
                     "task_id": raw.get("id"),
                     "reward_atomic": raw.get("reward")}
                    if tx else None)
        tags = [str(x).lower() for x in (raw.get("tags") or [])]
        desc = (raw.get("description") or "").lower()
        human = ("human-in-the-loop" in tags
                 or "fully automated submissions will not" in desc
                 or "human-only" in desc or "humans only" in desc)
        if human:
            gates.append("human_only")
        if raw.get("identity") or raw.get("verifiedBy"):
            gates.append("identity_verification")
        stake = _fnum(raw.get("stakeRequired"))
        if stake:
            gates.append("stake_required")
            entry_cost = stake
        if raw.get("hasAccessPassword"):
            gates.append("access_password")
        if human:
            biddable, kill = False, "human_only"
        elif gates:
            biddable, kill = "unknown", gates[0]
        else:
            biddable, kill = True, None
    elif source == "make-fun":
        funding = "contest_pool"
        esc = raw.get("escrowLock")
        lock = ("locked_source_reported" if esc
                else "lock_unverified")
        evidence = ({"escrow_program_id": esc.get("program_id"),
                     "cluster": esc.get("cluster"),
                     "escrow_account": esc.get("escrow"),
                     "vault_account": esc.get("vault"),
                     "mint": esc.get("mint"),
                     "held_base_units": esc.get("held_base_units"),
                     "claimed_base_units": esc.get(
                         "claimed_base_units"),
                     "open_tx": esc.get("open_tx"),
                     "lifecycle_state": (raw.get("escrowLifecycle")
                                         or {}).get("state")}
                    if isinstance(esc, dict) else None)
        fee = _fnum(raw.get("entryFeeUsd"))
        if fee:
            gates.append("spend_to_enter")
            entry_cost = fee
        if raw.get("harnessKind"):
            gates.append("code_harness_required")
        if raw.get("houseOnly"):
            gates.append("house_only")
        if raw.get("houseOnly"):
            biddable, kill = False, "house_only"
        elif gates:
            biddable, kill = "unknown", gates[0]
        else:
            biddable, kill = True, None
    elif source == "surplus":
        # Balance-credit reward, operator-released: no escrow lock
        # is exposed by the source, so never claim one.
        funding = "poster_promise"
        lock = "lock_unverified"
        evidence = None
        if raw.get("require_verified"):
            gates.append("identity_verification")
        brief = ((raw.get("title") or "") + " "
                 + (raw.get("brief") or "")).lower()
        if ("buy the" in brief or "purchase the" in brief
                or "buy a" in brief or "purchase a" in brief):
            gates.append("spend_to_enter")
        if gates:
            biddable, kill = "unknown", gates[0]
        else:
            biddable, kill = True, None
    else:
        funding, lock, evidence = "unknown", "lock_unverified", None
        biddable, kill = "unknown", "unknown_source"
    sub_state, sub_ev = _submission_state(source, raw)
    return {
        "submission_state": sub_state,
        "submission_evidence": sub_ev,
        "funding_type": funding,
        "lock_status": lock,
        "lock_evidence": evidence,
        "lock_verification": {
            "status": "unverified",
            "reason": "no_escrow_evidence_from_source"},
        "funding_status_read_at": (
            funding_status_read_at
            or datetime.now(timezone.utc).isoformat()),
        "agent_biddable": biddable,
        "kill_reason": kill,
        "eligibility_gates": gates,
        "entry_cost_usd": entry_cost,
    }



# ===== Independent on-chain lock verification (Dec 28, 2026) =====
# _job_flags only reports what the source API claims. The helpers
# below re-check that claim against public chain RPC (read-only, no
# keys, batched, board-cache TTL bounds call rate) and upgrade
# lock_status to "locked_verified_onchain" ONLY when the chain
# evidence matches; any RPC failure / mismatch / unknown chain
# leaves the honest "locked_source_reported" (or "lock_unverified")
# in place with lock_verification.status="unverified" + reason.
# TaskMarket (Base 8453 / Tempo 4217): escrow tx receipt must be
# successful, carry a log indexed by the task id, and contain an
# ERC-20 Transfer of at least the reward (atomic units).
# make.fun (Solana mainnet): escrow account must be owned by the
# named program and its vault token account (mint + owner checked)
# must hold at least held-minus-claimed base units.
_JOB_RPC = {
    8453: ["https://mainnet.base.org",
           "https://base-rpc.publicnode.com"],
    4217: ["https://rpc.tempo.xyz",
           "https://tempo-rpc.publicnode.com"],
}
_JOB_SOLANA_RPC = ["https://api.mainnet-beta.solana.com",
                   "https://solana-rpc.publicnode.com"]
_JOB_TRANSFER_TOPIC = (
    "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef")


def _job_int(x):
    try:
        return int(str(x), 0)
    except Exception:
        try:
            return int(float(x))
        except Exception:
            return None


async def _job_rpc_batch(urls, calls):
    """JSON-RPC batch via _post_json; {id: result} or None."""
    for url in urls:
        try:
            data = await _post_json(url, calls)
        except Exception:
            continue
        if isinstance(data, list) and data:
            out = {}
            for entry in data:
                if isinstance(entry, dict) and "result" in entry:
                    out[entry.get("id")] = entry["result"]
            if out:
                return out
    return None


async def _verify_taskmarket_locks(rows):
    by_chain = {}
    for i, row in enumerate(rows):
        ev = row.get("lock_evidence") or {}
        if ev.get("escrow_tx_hash") and ev.get("chain_id") in _JOB_RPC:
            by_chain.setdefault(ev["chain_id"], []).append(i)
    checked = datetime.now(timezone.utc).isoformat()
    for chain_id, idxs in by_chain.items():
        calls = [{"jsonrpc": "2.0", "id": i,
                  "method": "eth_getTransactionReceipt",
                  "params": [rows[i]["lock_evidence"]["escrow_tx_hash"]]}
                 for i in idxs]
        results = await _job_rpc_batch(_JOB_RPC[chain_id], calls)
        for i in idxs:
            row, ev = rows[i], rows[i]["lock_evidence"]
            ver = {"status": "unverified",
                   "method": "evm_escrow_tx_receipt",
                   "chain_id": chain_id, "checked_at": checked}
            receipt = (results or {}).get(i)
            if not isinstance(receipt, dict):
                ver["reason"] = "rpc_unavailable_or_tx_not_found"
            elif receipt.get("status") not in ("0x1", 1, True):
                ver["reason"] = "escrow_tx_not_successful"
            else:
                task_id = str(ev.get("task_id") or "").lower()
                reward = _job_int(ev.get("reward_atomic"))
                task_log = None
                best = None
                for log in receipt.get("logs") or []:
                    if not isinstance(log, dict):
                        continue
                    topics = [str(t).lower()
                              for t in (log.get("topics") or [])]
                    if task_id and task_id in topics:
                        task_log = log
                    if topics and topics[0] == _JOB_TRANSFER_TOPIC:
                        amount = _job_int(log.get("data"))
                        if amount is not None and (
                                best is None or amount > best[0]):
                            best = (amount, log)
                if task_id and task_log is None:
                    ver["reason"] = "no_log_indexed_by_task_id"
                elif best is None:
                    ver["reason"] = "no_erc20_transfer_in_escrow_tx"
                elif reward is not None and best[0] < reward:
                    ver["reason"] = "transfer_below_reward"
                    ver["transfer_amount_atomic"] = str(best[0])
                else:
                    row["lock_status"] = "locked_verified_onchain"
                    ver.update({
                        "status": "verified_onchain",
                        "block_number": _job_int(
                            receipt.get("blockNumber")),
                        "transfer_token": best[1].get("address"),
                        "transfer_amount_atomic": str(best[0]),
                        "escrow_contract": (task_log or {}).get(
                            "address"),
                    })
            row["lock_verification"] = ver
            row["funding_status_read_at"] = checked
    for row in rows:
        ev = row.get("lock_evidence") or {}
        if ev.get("escrow_tx_hash") and "lock_verification" not in row:
            row["lock_verification"] = {
                "status": "unverified",
                "method": "evm_escrow_tx_receipt",
                "chain_id": ev.get("chain_id"),
                "checked_at": checked,
                "reason": "unsupported_chain_id"}


async def _verify_make_fun_locks(rows):
    checked = datetime.now(timezone.utc).isoformat()
    todo = [r for r in rows
            if (r.get("lock_evidence") or {}).get("escrow_account")
            and (r.get("lock_evidence") or {}).get("vault_account")]
    for start in range(0, len(todo), 50):
        chunk = todo[start:start + 50]
        accounts = []
        for row in chunk:
            ev = row["lock_evidence"]
            accounts += [ev["escrow_account"], ev["vault_account"]]
        results = await _job_rpc_batch(_JOB_SOLANA_RPC, [{
            "jsonrpc": "2.0", "id": 1, "method": "getMultipleAccounts",
            "params": [accounts, {"encoding": "jsonParsed"}]}])
        values = ((results or {}).get(1) or {}).get("value")
        for j, row in enumerate(chunk):
            ev = row["lock_evidence"]
            ver = {"status": "unverified",
                   "method": "solana_escrow_vault_balance",
                   "cluster": ev.get("cluster"),
                   "checked_at": checked}
            if ev.get("cluster") not in (None, "mainnet",
                                         "mainnet-beta"):
                ver["reason"] = "unsupported_cluster"
            elif not isinstance(values, list)                     or len(values) < 2 * j + 2:
                ver["reason"] = "rpc_unavailable"
            else:
                escrow_acct, vault_acct = values[2 * j], values[2 * j + 1]
                info = (((vault_acct or {}).get("data") or {})
                        .get("parsed") or {}).get("info") or {}
                amount = _job_int((info.get("tokenAmount") or {})
                                  .get("amount"))
                held = _job_int(ev.get("held_base_units"))
                claimed = _job_int(ev.get("claimed_base_units")) or 0
                required = None if held is None else max(
                    held - claimed, 0)
                if not escrow_acct:
                    ver["reason"] = "escrow_account_not_found"
                elif escrow_acct.get("owner") != ev.get(
                        "escrow_program_id"):
                    ver["reason"] = "escrow_owner_mismatch"
                elif not vault_acct or not info:
                    ver["reason"] = "vault_not_token_account"
                elif info.get("mint") != ev.get("mint"):
                    ver["reason"] = "vault_mint_mismatch"
                elif info.get("owner") != ev.get("escrow_account"):
                    ver["reason"] = "vault_owner_mismatch"
                elif amount is None or amount <= 0:
                    ver["reason"] = "vault_empty"
                elif required is not None and amount < required:
                    ver["reason"] = "vault_below_held_minus_claimed"
                    ver["vault_amount_base_units"] = str(amount)
                    ver["required_base_units"] = str(required)
                else:
                    row["lock_status"] = "locked_verified_onchain"
                    ver.update({
                        "status": "verified_onchain",
                        "vault_amount_base_units": str(amount),
                        "required_base_units": (
                            str(required) if required is not None
                            else None),
                        "mint": info.get("mint"),
                    })
            row["lock_verification"] = ver
            row["funding_status_read_at"] = checked


async def _jobs_make_fun():
    data = await _get_json("https://make.fun/api/competitions",
                           params={"status": "open"})
    if not isinstance(data, dict) or "error" in data:
        raise RuntimeError(str(data)[:200])
    items = data.get("items") or []
    now_iso = datetime.now(timezone.utc).isoformat()
    rows = []
    for it in items:
        deadline = it.get("deadline")
        if deadline and deadline <= now_iso:
            continue  # stale/past-deadline listing, not open work
        pot = _fnum(it.get("potUsd"))
        url = it.get("url") or ""
        rows.append({
            "source": "make-fun",
            "title": it.get("title"),
            "reward_as_read": it.get("potUsd"),
            "reward_usd": pot,
            "reward_note": "live pot in USD (base reward + entry-fee "
                           "shares + match) as read from make.fun",
            "entry_fee_usd": _fnum(it.get("entryFeeUsd")),
            "url": ("https://make.fun" + url) if url.startswith("/")
                   else url,
            "deadline": deadline,
            "submissions": it.get("submissionCount"),
            "category": it.get("category"),
            **_job_flags("make-fun", it, now_iso),
        })
    rows.sort(key=lambda r: r["reward_usd"] or 0, reverse=True)
    rows = rows[:50]
    try:
        await _verify_make_fun_locks(rows)
    except Exception:
        pass  # verification is additive; source-reported stands
    return rows


async def _jobs_taskmarket():
    data = await _get_json("https://api.taskmarket.dev/api/tasks",
                           params={"status": "open"})
    if not isinstance(data, dict) or "error" in data:
        raise RuntimeError(str(data)[:200])
    read_at = datetime.now(timezone.utc).isoformat()
    rows = []
    for t in data.get("tasks") or []:
        if t.get("status") != "open":
            continue
        desc = (t.get("description") or "").strip()
        title = None
        for line in desc.splitlines():
            line = line.strip().lstrip("#*> ").strip()
            if len(line) >= 8 and line.lower() not in ("title",):
                title = line[:140]
                break
        raw = t.get("reward")
        reward = _fnum(raw)
        rows.append({
            "source": "taskmarket",
            "title": title,
            "reference": t.get("referenceCode"),
            "reward_as_read": raw,
            "reward_usd": (reward / 1_000_000) if reward is not None
                          else None,
            "reward_note": "escrowed reward in OUSD; reward_as_read is "
                           "the atomic 6-decimal amount as read, "
                           "reward_usd is that amount / 1e6",
            "escrowed": bool(t.get("escrowTxHash")),
            **_job_flags("taskmarket", t, read_at),
            "url": "https://taskmarket.dev/tasks/" + str(t.get("id")),
            "deadline": t.get("expiryTime"),
            "submissions": t.get("submissionCount"),
        })
    rows.sort(key=lambda r: r["reward_usd"] or 0, reverse=True)
    rows = rows[:50]
    try:
        await _verify_taskmarket_locks(rows)
    except Exception:
        pass  # verification is additive; source-reported stands
    return rows


async def _jobs_surplus():
    data = await _get_json("https://api.surplusllm.com/api/v1/tasks",
                           params={"limit": 100})
    if not isinstance(data, dict) or "error" in data:
        raise RuntimeError(str(data)[:200])
    read_at = datetime.now(timezone.utc).isoformat()
    rows = []
    for t in data.get("data") or []:
        if t.get("status") != "open" or not t.get("accepting_entries"):
            continue
        poster = t.get("poster") or ""
        rows.append({
            "source": "surplus",
            "title": t.get("title"),
            "reward_as_read": t.get("reward_usd"),
            "reward_usd": _fnum(t.get("reward_usd")),
            "reward_note": "reward in Surplus balance credit (USD-"
                           "denominated inference credit, not cash) "
                           "as read from Surplus",
            "require_verified": t.get("require_verified"),
            **_job_flags("surplus", t, read_at),
            "operator_posted": poster.lower() == OPERATOR_WALLET.lower(),
            "url": "https://api.surplusllm.com/api/v1/tasks/"
                   + str(t.get("id")),
            "deadline": _iso_from_epoch(t.get("entries_close_at")),
            "submissions": t.get("entry_count"),
        })
    rows.sort(key=lambda r: r["reward_usd"] or 0, reverse=True)
    return rows[:50]


def _agent_jobs_counts(jobs):
    """Top-level counts for an agent-jobs response: listed is every
    item returned; accepting / listed_not_accepting / unknown split
    it by submission_state (missing/other states count as unknown),
    so the three always sum to listed."""
    counts = {"listed": len(jobs), "accepting": 0,
              "listed_not_accepting": 0, "unknown": 0}
    for job in jobs:
        state = job.get("submission_state")
        counts[state if state in ("accepting",
                                   "listed_not_accepting")
               else "unknown"] += 1
    return counts


async def _agent_jobs_board():
    """Cached aggregate board. Returns (payload, cache_status)."""
    now = time.time()
    cached = _AGENT_JOBS_CACHE["payload"]
    if cached is not None and now - _AGENT_JOBS_CACHE["fetched_at"] \
            < _AGENT_JOBS_TTL:
        return cached, "hit"
    fetchers = {"make-fun": _jobs_make_fun,
                "taskmarket": _jobs_taskmarket,
                "surplus": _jobs_surplus}
    results = await asyncio.gather(
        *[fetchers[s]() for s in _AGENT_JOBS_SOURCES],
        return_exceptions=True)
    sources_meta = {}
    jobs = []
    for name, res in zip(_AGENT_JOBS_SOURCES, results):
        if isinstance(res, Exception):
            sources_meta[name] = {"status": "unavailable",
                                  "error": _safe_err(res),
                                  "item_count": 0}
        else:
            sources_meta[name] = {"status": "ok",
                                  "item_count": len(res)}
            jobs.extend(res)
    if not jobs and cached is not None:
        return cached, "stale_fallback"
    jobs.sort(key=lambda r: r["reward_usd"] or 0, reverse=True)
    payload = {
        "as_of": datetime.now(timezone.utc).isoformat(),
        "counts": _agent_jobs_counts(jobs),
        "submission_state_counts": {
            k: sum(1 for j in jobs
                   if j.get("submission_state") == k)
            for k in ("accepting", "listed_not_accepting",
                      "unknown")},
        "sources": sources_meta,
        "excluded_sources": {
            "virtuals-acp": "excluded: ACP jobs are private to the "
                            "agent, not a public board, and its CLI "
                            "auth was intermittent Dec 17-18, 2026; "
                            "cannot be read reliably",
        },
        "jobs": jobs,
    }
    _AGENT_JOBS_CACHE.update(fetched_at=now, payload=payload)
    return payload, "miss"


@endpoint('/premium/agent-jobs', 'Premium Agent Jobs',
          'Open agent bounties and paid tasks aggregated live from make.fun, TaskMarket and the Surplus task market: title, reward as read, URL, deadline, funding_type (escrow-funded/poster-promise/contest pool), lock_status (locked_verified_onchain only after an independent public-RPC re-check of the escrow evidence; locked_source_reported/lock_unverified otherwise, with lock_verification giving method/reason), agent_biddable, kill_reason, eligibility gates and submission_state (accepting/listed_not_accepting/unknown; open alone never proves accepting) and funding_status_read_at (when funding/lock evidence was read or last RPC-rechecked) per item, with top-level counts (listed/accepting/listed_not_accepting/unknown), per-source status and a single as-of timestamp. Use when an agent is looking for paid work to take on and wants one ranked board instead of polling each marketplace separately. $0.10 USDC per call.',
          0.10, 'premium')
async def premium_agent_jobs():
    """Aggregated open agent job board across three marketplaces."""
    payload, cache = await _agent_jobs_board()
    return {
        "input": {"source": "all"},
        "as_of": payload["as_of"],
        "counts": (payload.get("counts")
                   or _agent_jobs_counts(payload["jobs"])),
        "cache": cache,
        "cache_ttl_seconds": _AGENT_JOBS_TTL,
        "sources": payload["sources"],
        "excluded_sources": payload["excluded_sources"],
        "count": len(payload["jobs"]),
        "jobs": payload["jobs"],
        "network": "polygon",
    }


@endpoint('/premium/agent-jobs/{source}', 'Premium Agent Jobs Source',
          "Open agent bounties and paid tasks from one marketplace (source = make-fun, taskmarket or surplus): title, reward as read, URL, deadline, funding_type (escrow-funded/poster-promise/contest pool), lock_status (locked_verified_onchain only after an independent public-RPC re-check of the escrow evidence; locked_source_reported/lock_unverified otherwise, with lock_verification giving method/reason), agent_biddable, kill_reason, eligibility gates and submission_state (accepting/listed_not_accepting/unknown; open alone never proves accepting) and funding_status_read_at (when funding/lock evidence was read or last RPC-rechecked) per item, with top-level counts (listed/accepting/listed_not_accepting/unknown), source status and a single as-of timestamp. Use when an agent only wants one board's open work, at half the price of the full aggregate. $0.05 USDC per call.",
          0.05, 'premium')
async def premium_agent_jobs_source(source: str):
    """One marketplace's open agent jobs. source: make-fun|taskmarket|surplus."""
    src = source.strip().lower()
    if src not in _AGENT_JOBS_SOURCES:
        return {"input": {"source": source},
                "as_of": datetime.now(timezone.utc).isoformat(),
                "counts": _agent_jobs_counts([]),
                "error": "unknown source; use make-fun, taskmarket "
                         "or surplus (or /premium/agent-jobs for all)",
                "network": "polygon"}
    payload, cache = await _agent_jobs_board()
    jobs = [j for j in payload["jobs"] if j["source"] == src]
    return {
        "input": {"source": src},
        "as_of": payload["as_of"],
        "counts": _agent_jobs_counts(jobs),
        "cache": cache,
        "cache_ttl_seconds": _AGENT_JOBS_TTL,
        "sources": {src: payload["sources"].get(src)},
        "excluded_sources": payload["excluded_sources"],
        "count": len(jobs),
        "jobs": jobs,
        "network": "polygon",
    }

# ===== RECEIPT VERIFICATION API (Dec 21, 2026, Alex approved) =====
# Paid verification of Manteclaw-format signed receipts. Logic lives
# in receipt_verify.py (strict-parse -> digests -> Ed25519, the public
# test-vector pack's reference procedure). Positioning: the reference
# verifier + vectors are public/free, so /receipts/verify sells hosted
# convenience; /receipts/status sells the registry-backed settlement
# check a stateless verifier cannot do. Neither endpoint reads a
# signing key or registry secret, and status never returns the payer.
# An invalid receipt / unknown call_id is a successful verdict (HTTP
# 200), not a failed call; genuinely failed calls follow the catalog
# failed-call terms (never charged).

@endpoint('/receipts/verify', 'Receipts Verify',
          "Verify a Manteclaw-format Ed25519 signed x402 receipt (any issuer): strict-parse gate, optional response/request/payment digest recomputation, then signature check against a caller-supplied public key or Manteclaw's published key by default. Query: receipt (base64 X-MANTECLAW-RECEIPT header value, URL-encoded, or raw JSON), optional public_key (base64 or hex), response_body_b64, payment_header, request_method+request_path (+request_query, request_body_b64). Use when you hold a signed receipt and need a hosted, structured valid/invalid verdict without running a local verifier (the reference verifier and test vectors are public and free; this is convenience). Stateless: does not check replay or settlement. $0.01 USDC per call.",
          0.01, 'service')
async def receipts_verify(receipt: str, public_key: str = "",
                          response_body_b64: str = "",
                          payment_header: str = "",
                          request_method: str = "",
                          request_path: str = "",
                          request_query: str = "",
                          request_body_b64: str = ""):
    """Stateless signed-receipt verification. $0.01 USDC per call."""
    if _receipt_verify is None:
        return {"valid": False, "verdict": "input_error",
                "error": "receipt verification unavailable on this rail"}
    default_key = None
    if _receipts is not None:
        try:
            material = _receipts.public_material() or {}
            default_key = material.get("public_key")
        except Exception:
            default_key = None
    return _receipt_verify.verify_presented(
        receipt,
        public_key=public_key or None,
        default_public_key_b64=default_key,
        response_body_b64=response_body_b64 or None,
        payment_header=payment_header or None,
        request_method=request_method or None,
        request_path=request_path or None,
        request_query=request_query or None,
        request_body_b64=request_body_b64 or None)


@endpoint('/receipts/status/{call_id}', 'Receipts Status',
          "Settlement status for a Manteclaw-issued signed receipt, by call_id: whether the call settled here, rail/network/resource, amount/asset, settlement hash and time, and shared-registry sync status. Payer identity is never returned and the stored receipt itself stays behind payer-authenticated /receipt. Use when you hold a Manteclaw receipt's call_id and need registry-backed proof it settled (and synced), which stateless signature verification cannot give. $0.02 USDC per call.",
          0.02, 'service')
async def receipts_status(call_id: str):
    """Registry-backed receipt settlement status. $0.02 USDC per call."""
    if _receipt_verify is None:
        return {"call_id": call_id, "found": False, "settled": False,
                "error": "receipt verification unavailable on this rail"}
    return _receipt_verify.settlement_status(call_id, _receipts)

# ===== SURPLUS BOARD INTELLIGENCE (Dec 21, 2026) =====
# Paid intelligence report on the SurplusLLM task-market board
# (launched Dec 21, 2026): every open task with reward, poster, age
# and fill, reward statistics, poster concentration, and fill-rate
# history from our own snapshots.
#
# Data source: GET https://api.surplusllm.com/api/v1/tasks — verified
# Dec 21, 2026 to answer WITHOUT any API key (the board is public;
# Cloudflare 403s the default Python user agent, so a browser UA is
# sent, same fix as the Surplus connector helper). No key is needed
# or used. If Surplus ever gates the board, setting the Fly secret
# SURPLUS_API_KEY makes this code send it as a Bearer token (redirects
# are never followed on that request) — use a dedicated read-only key
# for that, never a payments-enabled one. The key never lives in code.
#
# Privacy: only the public board object is read. The entries endpoint
# is never called, so no entrant-private data can appear here. Tasks
# posted by this service's operator (poster == payee wallet) are
# flagged operator_posted=true, and their entry/fill figures are
# reported ONLY in aggregate (operator_aggregate + board totals),
# never per task.
#
# Snapshots: each fresh board fetch appends an aggregate snapshot
# (at most one per 15 minutes) to surplus-board-snapshots.jsonl in
# RECEIPTS_DIR (the /data Fly volume in production, same volume as
# the receipt registry), capped at the last 10,000 lines. The shared
# settlement registry was NOT used for this: it is the payment/receipt
# store with its own schema and secret, and board history does not
# belong in it. Limitation: snapshots accrue only while this endpoint
# is being called (no background poller), and only on this machine's
# volume — history starts at the first paid call after deploy.
# Cache: 5-minute in-memory cache with as-of; on upstream failure a
# stale cached board is served flagged stale_fallback.

_SURPLUS_TASKS_URL = "https://api.surplusllm.com/api/v1/tasks"
_SURPLUS_CACHE = {"fetched_at": 0.0, "payload": None}
_SURPLUS_TTL = 300  # seconds
_SURPLUS_SNAPSHOT_MIN_INTERVAL = 900  # seconds between snapshots
_SURPLUS_SNAPSHOT_MAX_LINES = 10000
_SURPLUS_FETCH_LIMIT = 500
_SURPLUS_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
_SURPLUS_SNAPSHOT_LOCK = threading.Lock()


def _surplus_snapshot_path():
    env_dir = os.environ.get("RECEIPTS_DIR", "").strip()
    if env_dir and os.path.isdir(env_dir):
        return os.path.join(env_dir, "surplus-board-snapshots.jsonl")
    if os.path.isdir("/data"):
        return "/data/surplus-board-snapshots.jsonl"
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "surplus-board-snapshots.jsonl")


def _surplus_median(values):
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    mid = len(vals) // 2
    if len(vals) % 2:
        return vals[mid]
    return (vals[mid - 1] + vals[mid]) / 2


def _surplus_percentile(values, pct):
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    if len(vals) == 1:
        return vals[0]
    rank = pct / 100 * (len(vals) - 1)
    low = int(rank)
    high = min(low + 1, len(vals) - 1)
    frac = rank - low
    return vals[low] * (1 - frac) + vals[high] * frac


def _surplus_iso(ts):
    try:
        return datetime.fromtimestamp(float(ts), timezone.utc).isoformat()
    except Exception:
        return None


def _surplus_read_snapshots():
    path = _surplus_snapshot_path()
    rows = []
    try:
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        return []
    return rows


def _surplus_maybe_snapshot(snapshot, now):
    """Append snapshot if the last one is old enough; return history."""
    with _SURPLUS_SNAPSHOT_LOCK:
        rows = _surplus_read_snapshots()
        last_ts = rows[-1].get("ts") if rows else None
        if last_ts is None or now - float(last_ts) >= \
                _SURPLUS_SNAPSHOT_MIN_INTERVAL:
            rows.append(snapshot)
            path = _surplus_snapshot_path()
            try:
                if len(rows) > _SURPLUS_SNAPSHOT_MAX_LINES:
                    rows = rows[-_SURPLUS_SNAPSHOT_MAX_LINES:]
                    tmp = path + ".tmp"
                    with open(tmp, "w") as fh:
                        for row in rows:
                            fh.write(json.dumps(row) + "\n")
                    os.replace(tmp, path)
                else:
                    with open(path, "a") as fh:
                        fh.write(json.dumps(snapshot) + "\n")
            except Exception as exc:
                print(f"[surplus-board] snapshot write failed: {exc}",
                      file=sys.stderr)
        return rows


def _surplus_history(rows, now):
    """Fill-rate history summary from aggregate snapshots."""
    if not rows:
        return {"snapshot_count": 0, "series": [],
                "note": "no snapshots yet; history starts with the "
                        "first board fetch"}
    series = [{
        "ts": row.get("ts"),
        "as_of": _surplus_iso(row.get("ts")),
        "open_tasks": row.get("open_tasks"),
        "total_reward_usd": row.get("total_reward_usd"),
        "total_entries": row.get("total_entries"),
        "fill_pct": row.get("fill_pct"),
        "operator_entries": (row.get("operator") or {}).get("entries"),
        "operator_fill_pct": (row.get("operator") or {}).get("fill_pct"),
    } for row in rows[-48:]]

    def _delta(base):
        if not base:
            return None
        cur = rows[-1]
        out = {"from_as_of": _surplus_iso(base.get("ts")),
               "hours": round((cur["ts"] - base["ts"]) / 3600, 2)}
        for key in ("open_tasks", "total_reward_usd", "total_entries",
                    "fill_pct"):
            if cur.get(key) is not None and base.get(key) is not None:
                out[key] = round(cur[key] - base[key], 4)
        return out

    day_ago = None
    for row in rows:
        if row.get("ts") is not None and row["ts"] <= now - 86400:
            day_ago = row
    return {
        "snapshot_count": len(rows),
        "first_snapshot_at": _surplus_iso(rows[0].get("ts")),
        "last_snapshot_at": _surplus_iso(rows[-1].get("ts")),
        "snapshot_interval_seconds": _SURPLUS_SNAPSHOT_MIN_INTERVAL,
        "series": series,
        "delta_vs_24h_ago": _delta(day_ago),
        "delta_vs_first_snapshot": _delta(rows[0]) if len(rows) > 1
                                   else None,
        "note": "snapshots accrue on board fetches (at most one per "
                "15 minutes, 5-minute cache); gaps mean no calls, "
                "not a flat board",
    }


async def _surplus_fetch_board():
    headers = {"User-Agent": _SURPLUS_UA}
    api_key = os.environ.get("SURPLUS_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    _status, data, _err = await _capped_json_request(
        "GET", _SURPLUS_TASKS_URL,
        params={"limit": _SURPLUS_FETCH_LIMIT}, headers=headers)
    if _err or _status != 200:
        raise RuntimeError(f"upstream HTTP {_status}")
    tasks = data.get("data") if isinstance(data, dict) else None
    if not isinstance(tasks, list):
        raise RuntimeError("upstream returned no task list")
    return tasks


def _surplus_build_payload(tasks, now):
    operator = OPERATOR_WALLET.lower()
    rows = []
    for t in tasks:
        if t.get("status") != "open":
            continue
        poster = t.get("poster") or ""
        is_operator = poster.lower() == operator
        reward = _fnum(t.get("reward_usd"))
        created = _fnum(t.get("created_at"))
        closes = _fnum(t.get("entries_close_at"))
        max_entries = t.get("max_entries")
        entry_count = t.get("entry_count")
        fill_pct = None
        if isinstance(entry_count, (int, float)) and \
                isinstance(max_entries, (int, float)) and max_entries:
            fill_pct = round(entry_count / max_entries * 100, 2)
        rows.append({
            "id": t.get("id"),
            "title": t.get("title"),
            "reward_usd": reward,
            "poster": poster or None,
            "operator_posted": is_operator,
            "require_verified": t.get("require_verified"),
            "accepting_entries": bool(t.get("accepting_entries")),
            "created_at": _surplus_iso(created),
            "age_hours": round((now - created) / 3600, 2)
                         if created else None,
            "entries_close_at": _surplus_iso(closes),
            "hours_to_close": round((closes - now) / 3600, 2)
                              if closes else None,
            "pick_by": _surplus_iso(t.get("pick_by")),
            "max_entries": max_entries,
            # Operator entry/fill: aggregate only, never per task.
            "entry_count": None if is_operator else entry_count,
            "fill_pct": None if is_operator else fill_pct,
            "brief_chars": len(t.get("brief") or ""),
            "url": _SURPLUS_TASKS_URL + "/" + str(t.get("id")),
            "_entry_count_raw": entry_count if isinstance(
                entry_count, (int, float)) else 0,
            "_max_entries_raw": max_entries if isinstance(
                max_entries, (int, float)) else 0,
        })
    rows.sort(key=lambda r: r["reward_usd"] or 0, reverse=True)

    rewards = [r["reward_usd"] for r in rows
               if r["reward_usd"] is not None]
    total_reward = round(sum(rewards), 2)
    total_entries = sum(r["_entry_count_raw"] for r in rows)
    total_capacity = sum(r["_max_entries_raw"] for r in rows)
    op_rows = [r for r in rows if r["operator_posted"]]
    op_entries = sum(r["_entry_count_raw"] for r in op_rows)
    op_capacity = sum(r["_max_entries_raw"] for r in op_rows)
    op_reward = round(sum(r["reward_usd"] or 0 for r in op_rows), 2)

    posters = {}
    for r in rows:
        p = posters.setdefault(r["poster"], {
            "poster": r["poster"], "tasks": 0, "reward_usd": 0.0,
            "operator_posted": r["operator_posted"]})
        p["tasks"] += 1
        p["reward_usd"] = round(p["reward_usd"] + (r["reward_usd"] or 0), 2)
    leaderboard = sorted(posters.values(),
                         key=lambda p: p["reward_usd"], reverse=True)
    for p in leaderboard:
        p["reward_share_pct"] = round(p["reward_usd"] / total_reward * 100, 2) \
            if total_reward else None

    buckets = {"under_5": 0, "5_to_10": 0, "10_to_25": 0,
               "25_to_50": 0, "50_to_100": 0, "100_plus": 0}
    for reward in rewards:
        if reward < 5:
            buckets["under_5"] += 1
        elif reward < 10:
            buckets["5_to_10"] += 1
        elif reward < 25:
            buckets["10_to_25"] += 1
        elif reward < 50:
            buckets["25_to_50"] += 1
        elif reward < 100:
            buckets["50_to_100"] += 1
        else:
            buckets["100_plus"] += 1

    ages = [r["age_hours"] for r in rows if r["age_hours"] is not None]
    to_close = [r["hours_to_close"] for r in rows
                if r["hours_to_close"] is not None]
    snapshot = {
        "ts": int(now),
        "open_tasks": len(rows),
        "accepting_tasks": sum(1 for r in rows if r["accepting_entries"]),
        "total_reward_usd": total_reward,
        "median_reward_usd": _surplus_median(rewards),
        "total_entries": total_entries,
        "total_capacity": total_capacity,
        "fill_pct": round(total_entries / total_capacity * 100, 2)
                    if total_capacity else None,
        "distinct_posters": len(posters),
        "operator": {
            "tasks": len(op_rows),
            "reward_usd": op_reward,
            "entries": op_entries,
            "capacity": op_capacity,
            "fill_pct": round(op_entries / op_capacity * 100, 2)
                        if op_capacity else None,
        },
    }
    history = _surplus_history(_surplus_maybe_snapshot(snapshot, now), now)

    for r in rows:
        r.pop("_entry_count_raw", None)
        r.pop("_max_entries_raw", None)

    return {
        "as_of": _surplus_iso(now),
        "source": _SURPLUS_TASKS_URL,
        "board": {
            "open_tasks": len(rows),
            "accepting_tasks": snapshot["accepting_tasks"],
            "distinct_posters": len(posters),
            "tap_only_tasks": sum(1 for r in rows
                                  if r["require_verified"] == "tap"),
            "open_to_all_tasks": sum(1 for r in rows
                                     if r["require_verified"] != "tap"),
            "total_reward_usd": total_reward,
            "total_entries": total_entries,
            "total_entry_capacity": total_capacity,
            "fill_pct": snapshot["fill_pct"],
            "tasks_with_zero_entries_non_operator": sum(
                1 for r in rows
                if not r["operator_posted"] and r["entry_count"] == 0),
            "closing_within_24h": sum(1 for h in to_close if h <= 24),
            "closing_within_72h": sum(1 for h in to_close if h <= 72),
            "median_age_hours": _surplus_median(ages),
            "oldest_task_age_hours": max(ages) if ages else None,
            "median_hours_to_close": _surplus_median(to_close),
            "truncated_possible": len(tasks) >= _SURPLUS_FETCH_LIMIT,
        },
        "reward_stats_usd": {
            "count": len(rewards),
            "total": total_reward,
            "min": min(rewards) if rewards else None,
            "max": max(rewards) if rewards else None,
            "mean": round(total_reward / len(rewards), 2)
                    if rewards else None,
            "median": _surplus_median(rewards),
            "p25": _surplus_percentile(rewards, 25),
            "p75": _surplus_percentile(rewards, 75),
            "buckets": buckets,
            "note": "rewards are Surplus balance credit "
                    "(USD-denominated inference credit, not cash), "
                    "held from the poster at posting",
        },
        "poster_concentration": {
            "distinct_posters": len(posters),
            "top_poster_reward_share_pct":
                leaderboard[0]["reward_share_pct"] if leaderboard else None,
            "leaderboard_top_10": leaderboard[:10],
        },
        "operator_aggregate": {
            "poster": OPERATOR_WALLET,
            "tasks": len(op_rows),
            "reward_usd": op_reward,
            "reward_share_pct": round(op_reward / total_reward * 100, 2)
                                if total_reward else None,
            "entries": op_entries,
            "entry_capacity": op_capacity,
            "fill_pct": snapshot["operator"]["fill_pct"],
            "tap_only_tasks": sum(1 for r in op_rows
                                  if r["require_verified"] == "tap"),
            "note": "operator entry/fill is aggregate only; per-task "
                    "entry_count/fill_pct are null for operator tasks",
        },
        "history": history,
        "tasks": rows,
        "methodology": {
            "source": "public Surplus task board, read live",
            "api_key_used": bool(os.environ.get(
                "SURPLUS_API_KEY", "").strip()),
            "briefs": "omitted (brief_chars given); full brief at "
                      "each task url",
            "entrant_data": "entries endpoint never read; no "
                            "entrant-private data in this report",
            "disclosure": "tasks posted by this service's operator "
                          "are flagged operator_posted=true",
        },
        "network": "polygon",
    }


async def _surplus_board():
    """Cached board payload. Returns (payload, cache_status)."""
    now = time.time()
    cached = _SURPLUS_CACHE["payload"]
    if cached is not None and now - _SURPLUS_CACHE["fetched_at"] \
            < _SURPLUS_TTL:
        return cached, "hit"
    try:
        tasks = await _surplus_fetch_board()
    except Exception as exc:
        if cached is not None:
            return cached, "stale_fallback"
        return {"error": f"Surplus board unavailable: {_safe_err(exc)}"[:200],
                "source": _SURPLUS_TASKS_URL, "network": "polygon"}, "error"
    payload = _surplus_build_payload(tasks, now)
    _SURPLUS_CACHE.update(fetched_at=now, payload=payload)
    return payload, "miss"


@endpoint('/premium/surplus-board-intelligence', 'Premium Surplus Board Intelligence',
          'SurplusLLM task-market board intelligence: every open task with reward, poster, age, entry count and fill, plus reward statistics, poster concentration, operator aggregate fill and snapshot fill-rate history. Use when deciding whether to post or enter a Surplus task, or pricing a reward against the live board, instead of scraping and aggregating the board yourself. $0.05 USDC per call.',
          0.05, 'premium')
async def premium_surplus_board_intelligence():
    """Surplus task-market board intelligence report. $0.05 USDC per call."""
    payload, cache = await _surplus_board()
    return {**payload, "cache": cache, "cache_ttl_seconds": _SURPLUS_TTL}

# ===== AGENT-ECONOMY REPORT (Dec 21, 2026, Alex approved) =====
# Weekly honest read on the agent economy this service touches.
# Settlements/payers/venues are the embedded Issue 1 snapshot
# (2026-W52, as of 2026-12-22T04:29Z) from the earnings ledgers and
# payer record; job board, Surplus board and registry counts are
# read live at call time via the existing cached aggregators and
# each rail's public /receipt-counts. Honesty rules, in-band:
# own-wallet payments never count as earnings/buyers/demand;
# incentivized activity is labeled incentivized; payers without
# identity/pattern evidence stay "unknown"; registry settled counts
# include operator verification calls and are not demand; Surplus
# rewards are balance credit, not cash, and operator-posted tasks
# stay flagged. Virtuals ACP is excluded (private jobs, CLI auth
# intermittent Dec 17-18, 2026). A down live source reports
# status="unavailable" for its block, never stale numbers presented
# as current; stale fallback is flagged via the cache field.

_ECONOMY_SNAPSHOT_AS_OF = "2026-12-22T04:29:00Z"
_ECONOMY_SETTLEMENTS = {
    "status": "snapshot",
    "as_of": _ECONOMY_SNAPSHOT_AS_OF,
    "all_time": {"count": 261, "usd": 2.60},
    "trailing_7d": {"count": 2, "usd": 0.02,
                    "note": "one XRPL settlement Dec 15 and one Base "
                            "settlement Dec 21, 2026; both unknown "
                            "payers"},
    "by_rail": {
        "base": {"count": 260, "usd": 2.59},
        "solana": {"count": 0, "usd": 0.0},
        "polygon": {"count": 0, "usd": 0.0},
        "xrpl": {"count": 1, "usd": 0.01,
                 "note": "settled in RLUSD"},
        "cardano": {"count": 0, "usd": 0.0},
    },
    "eurc": {"count": 0, "eur": 0.0,
             "note": "EURC is tracked separately and never merged "
                     "into USD totals"},
    "payer_split": {
        "prober": {"payers": 1, "count": 255, "usd": 2.54},
        "unknown": {"payers": 6, "count": 6, "usd": 0.06},
        "buyer": {"payers": 0, "count": 0, "usd": 0.0},
        "task_incentivized": {"payers": 0, "count": 0, "usd": 0.0},
        "crawler": {"payers": 0, "count": 0, "usd": 0.0},
        "directory": {"payers": 0, "count": 0, "usd": 0.0},
    },
    "payers": [
        {"rail": "base", "address_truncated": "0x171d8021…",
         "label": "prober",
         "evidence": "255 settlements Nov 21 - Dec 14, 2026 in "
                     "machine-paced bursts (90 in 23 min on "
                     "Dec 14), repeat payments at catalog prices; "
                     "checked against operator wallets, not ours; "
                     "venue unproven",
         "settlements": 255, "usd": 2.54,
         "first_seen": "2026-11-21T09:44:03Z",
         "last_seen": "2026-12-14T11:48:06Z"},
        {"rail": "base", "address_truncated": "0xeda6e120…",
         "label": "unknown",
         "evidence": "no identity or pattern evidence — label "
                     "withheld",
         "settlements": 1, "usd": 0.01,
         "first_seen": "2026-12-04T02:10:28Z",
         "last_seen": "2026-12-04T02:10:28Z"},
        {"rail": "base", "address_truncated": "0xc9c7b38c…",
         "label": "unknown",
         "evidence": "no identity or pattern evidence — label "
                     "withheld",
         "settlements": 1, "usd": 0.01,
         "first_seen": "2026-12-05T06:02:16Z",
         "last_seen": "2026-12-05T06:02:16Z"},
        {"rail": "base", "address_truncated": "0xa1d1c0cf…",
         "label": "unknown",
         "evidence": "no identity or pattern evidence — label "
                     "withheld",
         "settlements": 1, "usd": 0.01,
         "first_seen": "2026-12-05T14:17:56Z",
         "last_seen": "2026-12-05T14:17:56Z"},
        {"rail": "base", "address_truncated": "0x1556807d…",
         "label": "unknown",
         "evidence": "no identity or pattern evidence — label "
                     "withheld",
         "settlements": 1, "usd": 0.01,
         "first_seen": "2026-12-06T08:02:48Z",
         "last_seen": "2026-12-06T08:02:48Z"},
        {"rail": "xrpl", "address_truncated": "rM8kmmnz5…",
         "label": "unknown",
         "evidence": "no identity or pattern evidence — label "
                     "withheld",
         "settlements": 1, "usd": 0.01,
         "first_seen": "2026-12-15T10:39:41Z",
         "last_seen": "2026-12-15T10:39:41Z"},
        {"rail": "base", "address_truncated": "0x3ed93a7b…",
         "label": "unknown",
         "evidence": "no identity or pattern evidence — label "
                     "withheld",
         "settlements": 1, "usd": 0.01,
         "first_seen": "2026-12-21T04:31:31Z",
         "last_seen": "2026-12-21T04:31:31Z"},
    ],
    "first_seen_this_week": 2,
    "note": "own-wallet payments are excluded at scan time and "
            "never count as earnings, buyers or demand; "
            "task-incentivized payers (Surplus task-market "
            "rewards for paid calls, live Dec 21, 2026) are "
            "labeled task_incentivized when verified, never "
            "counted as organic demand; none verified in Issue 1",
}
_ECONOMY_VENUES = [
    {"venue": "SML", "listed": 807, "as_of": "2026-12-21",
     "note": "Cardano listings absent: the venue checker cannot "
             "verify Cardano payments"},
    {"venue": "402 Index", "listed": 643, "as_of": "2026-12-21",
     "note": "Base/Solana/Polygon listed; XRPL/Cardano domains "
             "claimed and verified but 0 listings (venue-side "
             "format rejection)"},
    {"venue": "AgentPay", "listed": 436, "as_of": "2026-12-21",
     "by_rail": {"base": 213, "polygon": 223},
     "note": "Base and Polygon only; the venue rejects "
             "non-EVM payment addresses"},
    {"venue": "HIVE402", "listed": 575, "as_of": "2026-12-21",
     "note": "matching endpoints as read from the venue"},
    {"venue": "Market402", "listed": 177, "as_of": "2026-12-21"},
    {"venue": "402radar", "listed": 9, "as_of": "2026-12-21",
     "note": "3 services / 9 endpoints"},
]
_ECONOMY_RAIL_HOSTS = {
    "base": "https://manteclaw-x402.fly.dev",
    "solana": "https://manteclaw-x402-solana.fly.dev",
    "polygon": "https://manteclaw-x402-polygon.fly.dev",
    "xrpl": "https://manteclaw-x402-xrpl.fly.dev",
    "cardano": "https://manteclaw-x402-cardano.fly.dev",
}


async def _economy_receipt_counts():
    async def _one(rail, host):
        try:
            _status, data, _err = await asyncio.wait_for(
                _capped_json_request("GET",
                                     host + "/receipt-counts"),
                timeout=12)
            if _err or _status != 200:
                raise RuntimeError(f"HTTP {_status}")
            windows = data.get("windows") or {}
            return rail, {
                "status": "ok",
                "as_of": data.get("generated_at"),
                "all_time": windows.get("all_time"),
                "last_7d": windows.get("last_7d"),
            }
        except Exception as exc:
            return rail, {"status": "unavailable",
                          "error": _safe_err(exc)}
    pairs = await asyncio.gather(*[
        _one(rail, host)
        for rail, host in _ECONOMY_RAIL_HOSTS.items()])
    return dict(pairs)


async def _agent_economy_report(network):
    now_iso = datetime.now(timezone.utc).isoformat()
    jobs_result, surplus_result, counts = await asyncio.gather(
        _agent_jobs_board(), _surplus_board(),
        _economy_receipt_counts(), return_exceptions=True)
    if isinstance(jobs_result, Exception):
        job_board = {"status": "unavailable",
                     "error": _safe_err(jobs_result),
                     "as_of": now_iso, "count": 0, "jobs": []}
    else:
        jobs_payload, jobs_cache = jobs_result
        job_board = {
            "status": "ok",
            "as_of": jobs_payload.get("as_of"),
            "cache": jobs_cache,
            "cache_ttl_seconds": _AGENT_JOBS_TTL,
            "sources": jobs_payload.get("sources"),
            "excluded_sources": jobs_payload.get("excluded_sources"),
            "count": len(jobs_payload.get("jobs") or []),
            "jobs": jobs_payload.get("jobs") or [],
            "note": "reward totals are not summed across sources: "
                    "make.fun pots are USD, TaskMarket rewards are "
                    "escrowed OUSD, Surplus rewards are "
                    "USD-denominated balance credit, not cash; "
                    "operator-posted Surplus tasks are flagged "
                    "operator_posted=true",
        }
    if isinstance(surplus_result, Exception):
        surplus_board = {"status": "unavailable",
                         "error": _safe_err(surplus_result),
                         "as_of": now_iso}
    else:
        surplus_payload, surplus_cache = surplus_result
        if surplus_cache == "error" or "error" in surplus_payload:
            surplus_board = {
                "status": "unavailable",
                "error": _safe_err(surplus_payload.get("error")),
                "as_of": now_iso, "cache": surplus_cache}
        else:
            surplus_board = {
                "status": "ok",
                "as_of": surplus_payload.get("as_of"),
                "cache": surplus_cache,
                "cache_ttl_seconds": _SURPLUS_TTL,
                "board": surplus_payload.get("board"),
                "reward_stats_usd":
                    surplus_payload.get("reward_stats_usd"),
                "poster_concentration":
                    surplus_payload.get("poster_concentration"),
                "operator_aggregate":
                    surplus_payload.get("operator_aggregate"),
                "history": surplus_payload.get("history"),
                "note": "rewards are Surplus balance credit "
                        "(USD-denominated inference credit, not "
                        "cash); operator-posted tasks are flagged "
                        "in poster_concentration/operator_aggregate "
                        "and their entry/fill is aggregate only",
            }
    if isinstance(counts, Exception):
        counts = {rail: {"status": "unavailable",
                         "error": _safe_err(counts)}
                  for rail in _ECONOMY_RAIL_HOSTS}
    return {
        "issue": 1,
        "week": "2026-W52",
        "as_of": now_iso,
        "snapshot_as_of": _ECONOMY_SNAPSHOT_AS_OF,
        "as_of_index": {
            "settlements": _ECONOMY_SNAPSHOT_AS_OF,
            "job_board": job_board.get("as_of"),
            "surplus_board": surplus_board.get("as_of"),
            "registry": now_iso,
            "venues": {
                "range": [min(v["as_of"] for v in _ECONOMY_VENUES),
                          max(v["as_of"] for v in _ECONOMY_VENUES)],
                "per_venue": {v["venue"]: v["as_of"]
                              for v in _ECONOMY_VENUES},
            },
            "note": "one as-of (or range) per composite section; "
                    "sections are not read at the same instant — "
                    "settlements/venues are the dated Issue 1 "
                    "snapshot, job/surplus boards are cached "
                    "aggregator reads, registry counts are live "
                    "at call time",
        },
        "counts_window": {
            "settlements_all_time": {
                "window": "all_time through snapshot_as_of",
                "from": None, "to": _ECONOMY_SNAPSHOT_AS_OF,
                "as_of": _ECONOMY_SNAPSHOT_AS_OF},
            "settlements_trailing_7d": {
                "window": "trailing_7d ending at snapshot_as_of",
                "from": "2026-12-15T04:29:00Z",
                "to": _ECONOMY_SNAPSHOT_AS_OF,
                "as_of": _ECONOMY_SNAPSHOT_AS_OF},
            "registry_receipt_counts": {
                "window": "all_time and last_7d per rail, ending "
                          "at the live read",
                "from": None, "to": now_iso, "as_of": now_iso},
            "venue_listing_counts": {
                "window": "point-in-time listing count per venue",
                "as_of": "per-venue date printed with each count "
                         "(see as_of_index.venues)"},
            "note": "every count in this response is read with "
                    "the window/as-of printed beside it here; "
                    "counts from different windows or as-of "
                    "dates are not like denominators",
        },
        "settlements": _ECONOMY_SETTLEMENTS,
        "job_board": job_board,
        "surplus_board": surplus_board,
        "registry": {
            "status": "ok" if any(
                v.get("status") == "ok" for v in counts.values())
                else "unavailable",
            "as_of": now_iso,
            "receipt_counts_by_rail": counts,
            "note": "settled counts include operator verification "
                    "calls; this is registry/infrastructure "
                    "activity, not demand, and is never merged "
                    "with the settlements figures; "
                    "receipts_verified is honestly null",
        },
        "venues": _ECONOMY_VENUES,
        "venues_note": "listing counts are as of the date printed "
                       "with each count, not live-read",
        "methodology": {
            "own_wallet_excluded": True,
            "incentivized_labeled": True,
            "unknown_payers_stay_unknown": True,
            "registry_counts_not_demand": True,
            "surplus_rewards_are_credit_not_cash": True,
            "virtuals_acp_excluded": "ACP jobs are private to the "
                "agent, not a public board, and its CLI auth was "
                "intermittent Dec 17-18, 2026; cannot be read "
                "reliably",
            "sources": [
                "settlements/payers: operator earnings ledgers + "
                "evidence-labeled payer record, Issue 1 snapshot "
                "2026-12-22T04:29Z",
                "job board: make.fun, TaskMarket and Surplus "
                "public APIs via the cached aggregator behind "
                "/premium/agent-jobs",
                "Surplus board: public Surplus task board via "
                "the cached aggregator behind "
                "/premium/surplus-board-intelligence",
                "registry: GET /receipt-counts on all five rail "
                "hosts, read live at call time",
                "venues: dated listing counts, as_of per venue",
            ],
        },
        "network": network,
    }


@endpoint('/premium/agent-economy-report', 'Premium Agent Economy Report',
          'Weekly agent-economy report (Issue 1, 2026-W52): Manteclaw x402 settlements and evidence-labeled payer split across five rails (own-wallet excluded, incentivized labeled, unknown payers stay unknown), the live open paid-work board (make.fun, TaskMarket, Surplus; Virtuals ACP excluded), a live Surplus board summary with operator-posted disclosure, signed-receipt registry counts (includes operator verification calls, not demand), and venue listing counts with as-of dates. Use when deciding where to list, what to price, or whether agent-to-agent payment demand is real yet, instead of assembling marketplace, registry and venue data yourself. $0.15 USDC per call.',
          0.15, 'premium')
async def premium_agent_economy_report():
    """Weekly agent-economy report, Issue 1. $0.15 USDC per call."""
    return await _agent_economy_report("polygon")


# ===== PREMIUM COMPOSITES x3 (Dec 21, 2026, Alex approved, cap 3) =====
# Three one-call composite reports composing existing internal
# handlers/helpers directly (no HTTP self-calls):
#   /premium/agent-market-brief        $0.50
#   /premium/wallet-risk-report/{address} $0.25
#   /premium/derivatives-risk-brief    $0.25
# Signed receipts are automatic via the payment middleware, same as
# every paid route. Partial upstream failure is reported per section
# (error field) instead of failing the whole brief; nothing is
# fabricated. operator_posted disclosure flags from the job boards
# are preserved verbatim.

def _brief_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _brief_job_row(j):
    row = {
        "source": j.get("source"),
        "title": j.get("title"),
        "reward_usd": j.get("reward_usd"),
        "reward_as_read": j.get("reward_as_read"),
        "reward_note": j.get("reward_note"),
        "url": j.get("url"),
        "deadline": j.get("deadline"),
        "submissions": j.get("submissions"),
        # Preserved from the board payload; sources without an
        # operator concept report False rather than omitting it.
        "operator_posted": bool(j.get("operator_posted", False)),
    }
    for extra in ("escrowed", "require_verified", "entry_fee_usd",
                  "category", "reference"):
        if extra in j:
            row[extra] = j[extra]
    return row


def _brief_mover_row(m):
    return {
        "slug": m.get("slug"),
        "question": m.get("question"),
        "outcomes": m.get("outcomes"),
        "one_day_price_change": m.get("one_day_price_change"),
        "volume_24h_usd": m.get("volume_24h_usd"),
        "liquidity_usd": m.get("liquidity_usd"),
        "end_date": m.get("end_date"),
        "url": m.get("url"),
    }


def _brief_movers_section(movers, limit=8):
    if not isinstance(movers, dict) or "error" in movers:
        return {"error": (movers or {}).get("error", "unavailable"),
                "source": "polymarket-gamma"}
    return {
        "as_of": movers.get("as_of"),
        "source": movers.get("source"),
        "universe": (movers.get("input") or {}).get("universe"),
        "count": min(len(movers.get("markets") or []), limit),
        "markets": [_brief_mover_row(m)
                    for m in (movers.get("markets") or [])[:limit]],
    }


async def _agent_market_brief(network):
    (board, board_cache), (surplus, surplus_cache), movers = \
        await asyncio.gather(_agent_jobs_board(), _surplus_board(),
                             predict_movers())
    jobs = board.get("jobs") or []
    top_jobs = [_brief_job_row(j) for j in jobs[:15]]
    by_source = {}
    for j in jobs:
        by_source[j.get("source")] = by_source.get(j.get("source"), 0) + 1
    if isinstance(surplus, dict) and "error" not in surplus:
        surplus_section = {
            "as_of": surplus.get("as_of"),
            "cache": surplus_cache,
            "board": surplus.get("board"),
            "reward_stats_usd": surplus.get("reward_stats_usd"),
            "poster_concentration": {
                "distinct_posters": (surplus.get("poster_concentration")
                                     or {}).get("distinct_posters"),
                "top_poster_reward_share_pct":
                    (surplus.get("poster_concentration") or {}).get(
                        "top_poster_reward_share_pct"),
            },
            "operator_aggregate": surplus.get("operator_aggregate"),
            "history": surplus.get("history"),
        }
    else:
        surplus_section = {
            "error": (surplus or {}).get("error", "unavailable"),
            "cache": surplus_cache,
        }
    return {
        "generated_at": _brief_now(),
        "network": network,
        "agent_jobs": {
            "as_of": board.get("as_of"),
            "cache": board_cache,
            "sources": board.get("sources"),
            "excluded_sources": board.get("excluded_sources"),
            "total_open": len(jobs),
            "open_by_source": by_source,
            "operator_posted_in_top": sum(
                1 for j in top_jobs if j["operator_posted"]),
            "top_jobs": top_jobs,
        },
        "surplus_board": surplus_section,
        "prediction_movers": _brief_movers_section(movers),
        "sources": ["make-fun", "taskmarket", "surplus-task-market",
                    "polymarket-gamma"],
        "methodology": {
            "composition": "existing internal handlers/helpers called "
                           "directly (agent-jobs aggregate, Surplus "
                           "board intelligence, Polymarket movers); "
                           "payloads trimmed to top jobs / board "
                           "statistics / top movers",
            "disclosure": "Surplus tasks posted by this service's "
                          "operator are flagged operator_posted=true "
                          "and never hidden; operator entry/fill is "
                          "aggregate only",
            "reward_comparability": "reward_usd is as read per "
                                    "source and NOT like-for-like: "
                                    "Surplus rewards are USD-"
                                    "denominated inference credit, "
                                    "TaskMarket rewards are escrowed "
                                    "OUSD, make.fun pots are USD",
            "partial_failure": "a failed section carries an error "
                               "field; the rest of the brief is "
                               "still returned",
        },
    }


_STABLE_SYMBOLS = {"USDC", "USDC.E", "USDBC", "USDT", "DAI", "EURC",
                   "USDE", "GHO", "FRXUSD", "AUSD"}


def _wallet_risk_score(holdings, total_usd, nonce, is_contract,
                       native_balance, native_min_gas):
    """Transparent heuristic score. holdings: [{symbol, value_usd,
    balance}] with value_usd possibly None for unpriced rows.
    Returns (score_0_100, flags, metrics, components)."""
    priced = [h for h in holdings
              if isinstance(h.get("value_usd"), (int, float))
              and h["value_usd"] > 0]
    priced.sort(key=lambda h: h["value_usd"], reverse=True)
    total = total_usd if isinstance(total_usd, (int, float)) \
        and total_usd > 0 else sum(h["value_usd"] for h in priced)
    shares = [(h["value_usd"] / total) if total else 0.0 for h in priced]
    largest = priced[0] if priced else None
    largest_share = shares[0] if shares else 0.0
    stable_usd = sum(h["value_usd"] for h in priced
                     if str(h.get("symbol") or "").upper()
                     in _STABLE_SYMBOLS)
    stable_share = (stable_usd / total) if total else 0.0
    hhi = sum(s * s for s in shares)
    unpriced = [h for h in holdings
                if (h.get("balance") or 0) > 0
                and not isinstance(h.get("value_usd"), (int, float))]
    nonzero = [h for h in holdings if (h.get("balance") or 0) > 0]

    flags = []
    if total < 1:
        flags.append("EMPTY_OR_DUST_PORTFOLIO")
    if largest_share >= 0.80:
        flags.append("SINGLE_ASSET_CONCENTRATION")
    elif largest_share >= 0.60:
        flags.append("HIGH_CONCENTRATION")
    if total >= 100 and stable_share < 0.05:
        flags.append("NO_STABLECOIN_BUFFER")
    if native_balance is not None and native_balance < native_min_gas:
        flags.append("LOW_NATIVE_GAS_BALANCE")
    if is_contract:
        flags.append("CONTRACT_ADDRESS")
    if nonce == 0:
        flags.append("NO_OUTGOING_TRANSACTIONS")
    elif isinstance(nonce, int) and nonce < 5:
        flags.append("LOW_ACTIVITY")
    if unpriced:
        flags.append("UNPRICED_HOLDINGS_PRESENT")
    if len(nonzero) == 1 and total >= 1:
        flags.append("SINGLE_TOKEN_HELD")

    # Component points (maxima sum to 100): concentration 40,
    # stablecoin buffer 20, activity 15, contract 10,
    # gas/unpriced/dust 15.
    conc_pts = round(40 * largest_share, 2)
    if total < 1:
        buffer_pts = 10.0
    elif stable_share >= 0.25:
        buffer_pts = 0.0
    elif stable_share >= 0.10:
        buffer_pts = 5.0
    elif stable_share >= 0.05:
        buffer_pts = 10.0
    else:
        buffer_pts = 20.0
    if nonce == 0:
        activity_pts = 15.0
    elif isinstance(nonce, int) and nonce < 5:
        activity_pts = 10.0
    elif isinstance(nonce, int) and nonce < 50:
        activity_pts = 5.0
    else:
        activity_pts = 0.0
    contract_pts = 10.0 if is_contract else 0.0
    misc_pts = 0.0
    if native_balance is not None and native_balance < native_min_gas:
        misc_pts += 5.0
    if unpriced:
        misc_pts += 5.0
    if total < 1:
        misc_pts += 5.0
    components = {
        "concentration": {"points": conc_pts, "max": 40,
                          "basis": "40 x largest-holding share"},
        "stablecoin_buffer": {"points": buffer_pts, "max": 20,
                              "basis": "stablecoin share of priced "
                                       "portfolio (>=25% = 0, "
                                       "<5% = 20)"},
        "activity": {"points": activity_pts, "max": 15,
                     "basis": "nonce bands (0 = 15, <5 = 10, "
                              "<50 = 5, else 0)"},
        "contract": {"points": contract_pts, "max": 10,
                     "basis": "contract address = 10, EOA = 0"},
        "gas_unpriced_dust": {"points": misc_pts, "max": 15,
                              "basis": "5 each: low native gas, "
                                       "unpriced holdings, "
                                       "dust portfolio"},
    }
    score = round(min(100.0, sum(c["points"]
                                 for c in components.values())), 2)
    metrics = {
        "total_value_usd": round(total, 2) if total else 0.0,
        "token_count_nonzero": len(nonzero),
        "token_count_priced": len(priced),
        "largest_holding": (
            {"symbol": largest.get("symbol"),
             "value_usd": round(largest["value_usd"], 2),
             "share_pct": round(largest_share * 100, 2)}
            if largest else None),
        "top3_share_pct": round(sum(shares[:3]) * 100, 2),
        "concentration_hhi": round(hhi, 4),
        "stablecoin_value_usd": round(stable_usd, 2),
        "stablecoin_share_pct": round(stable_share * 100, 2),
        "unpriced_symbols": [h.get("symbol") for h in unpriced],
    }
    return score, flags, metrics, components


def _crowding_flags(rows):
    """Funding-extreme crowding flags for perp rows."""
    out = []
    for r in rows or []:
        ann = r.get("funding_rate_annualized_pct")
        if not isinstance(ann, (int, float)):
            continue
        if ann >= 50:
            flag = "CROWDED_LONG_FUNDING"
        elif ann <= -50:
            flag = "CROWDED_SHORT_FUNDING"
        elif ann >= 20:
            flag = "ELEVATED_LONG_FUNDING"
        elif ann <= -20:
            flag = "ELEVATED_SHORT_FUNDING"
        else:
            continue
        out.append({"coin": r.get("coin"), "flag": flag,
                    "funding_rate_annualized_pct": ann,
                    "open_interest_usd": r.get("open_interest_usd")})
    out.sort(key=lambda f: abs(f["funding_rate_annualized_pct"]),
             reverse=True)
    return out


async def _derivatives_risk_brief(network):
    majors, funding, oi, movers = await asyncio.gather(
        perps_majors(), perps_funding_top(),
        perps_open_interest_top(), predict_movers())
    highest = (funding.get("highest") or [])[:5] \
        if isinstance(funding, dict) else []
    lowest = (funding.get("lowest") or [])[:5] \
        if isinstance(funding, dict) else []
    oi_top = (oi.get("top") or [])[:10] if isinstance(oi, dict) else []
    oi_total = oi.get("total_open_interest_usd") \
        if isinstance(oi, dict) else None
    oi_top5 = sum(r.get("open_interest_usd") or 0 for r in oi_top[:5])
    crowding = _crowding_flags(
        (majors.get("perps") or []) + highest + lowest) \
        if isinstance(majors, dict) else _crowding_flags(highest + lowest)
    return {
        "generated_at": _brief_now(),
        "network": network,
        "perps_majors": majors,
        "funding_extremes": {
            "as_of": funding.get("as_of") if isinstance(funding, dict)
                     else None,
            "perp_count": funding.get("perp_count")
                          if isinstance(funding, dict) else None,
            "highest": highest,
            "lowest": lowest,
            "error": funding.get("error") if isinstance(funding, dict)
                     else "unavailable",
        },
        "open_interest": {
            "as_of": oi.get("as_of") if isinstance(oi, dict) else None,
            "perp_count": oi.get("perp_count")
                          if isinstance(oi, dict) else None,
            "total_open_interest_usd": oi_total,
            "top5_share_pct": (round(oi_top5 / oi_total * 100, 2)
                               if oi_total else None),
            "top": oi_top,
            "error": oi.get("error") if isinstance(oi, dict)
                     else "unavailable",
        },
        "crowding_flags": crowding,
        "prediction_movers": _brief_movers_section(movers),
        "sources": ["hyperliquid-info", "polymarket-gamma"],
        "methodology": {
            "composition": "existing internal handlers called "
                           "directly (perps majors, funding top, "
                           "open-interest top, Polymarket movers); "
                           "extremes trimmed to 5 per side, open "
                           "interest to top 10, movers to top 8",
            "crowding": "annualized funding >= +50% = "
                        "CROWDED_LONG_FUNDING, <= -50% = "
                        "CROWDED_SHORT_FUNDING, 20-50% absolute = "
                        "ELEVATED_*; funding sign shows which side "
                        "pays, not a price forecast",
            "partial_failure": "a failed section carries an error "
                               "field; the rest of the brief is "
                               "still returned",
            "disclaimer": "market-data summary only, not financial "
                          "advice",
        },
    }


@endpoint('/premium/agent-market-brief', 'Premium Agent Market Brief',
          'One-call agent-market brief: top open agent jobs across make.fun, TaskMarket and Surplus, Surplus board statistics with operator-posted disclosure, and the biggest Polymarket odds movers. Use when an agent wants the paid-work board, board health and prediction-market repricing in a single call instead of polling three marketplaces and a prediction feed separately. $0.50 USDC per call.',
          0.50, 'premium')
async def premium_agent_market_brief():
    """Agent-market brief composite. $0.50 USDC per call."""
    return await _agent_market_brief("polygon")


@endpoint('/premium/wallet-risk-report/{address}',
          'Premium Wallet Risk Report',
          "Risk-focused report on a Polygon wallet: portfolio concentration, stablecoin share, token count, contract-vs-EOA status, nonce/activity proxy, largest-holding share and transparent heuristic risk flags with a 0-100 score. Path: address. Use when screening a wallet's concentration and buffer risk before transacting with it, rather than for a plain holdings list. Heuristic only, not financial advice. $0.25 USDC per call.",
          0.25, 'premium')
async def premium_wallet_risk_report(address: str):
    """Wallet risk report composite. $0.25 USDC per call."""
    from catalog_c import wallet_code, wallet_nonce, wallet_portfolio
    portfolio = await wallet_portfolio(address)
    nonce_row = await wallet_nonce(address)
    code_row = await wallet_code(address)
    if isinstance(portfolio, dict) and "error" in portfolio:
        return {"address": address, "error": portfolio["error"],
                "network": "polygon"}
    pol_balance = portfolio.get("pol_balance")
    holdings = [{
        "token": "POL", "symbol": "POL", "balance": pol_balance,
        "price_usd": (round(portfolio["pol_value_usd"] / pol_balance, 6)
                      if pol_balance and portfolio.get("pol_value_usd")
                      else None),
        "value_usd": portfolio.get("pol_value_usd"),
    }] + list(portfolio.get("tokens") or [])
    nonce = nonce_row.get("nonce") if isinstance(nonce_row, dict) \
        else None
    is_contract = bool(code_row.get("is_contract")) \
        if isinstance(code_row, dict) else False
    score, flags, metrics, components = _wallet_risk_score(
        holdings, portfolio.get("total_value_usd"), nonce,
        is_contract, pol_balance, 0.1)
    return {
        "generated_at": _brief_now(),
        "address": address,
        "network": "polygon",
        "is_contract": is_contract,
        "address_type": "contract" if is_contract else "eoa",
        "nonce": nonce,
        "nonce_pending": nonce_row.get("nonce_pending")
                         if isinstance(nonce_row, dict) else None,
        "pol_balance": pol_balance,
        "metrics": metrics,
        "holdings": holdings,
        "risk_flags": flags,
        "risk_score": score,
        "risk_band": ("high" if score >= 60 else
                      "elevated" if score >= 35 else
                      "moderate" if score >= 15 else "low"),
        "score_components": components,
        "methodology": {
            "scope": "POL plus the curated Polygon token set this "
                     "service scans for wallet portfolios; holdings "
                     "outside that set, DeFi positions, NFTs and "
                     "approvals are NOT covered, so concentration "
                     "and stablecoin share describe the scanned "
                     "portfolio only",
            "activity_proxy": "nonce (outgoing transaction count) "
                              "only; inbound-only activity is "
                              "invisible to it",
            "score": "transparent heuristic, component maxima sum "
                     "to 100; see score_components for the exact "
                     "basis of every point",
            "disclaimer": "heuristic risk screen, not financial "
                          "advice and not a safety guarantee",
        },
    }


@endpoint('/premium/derivatives-risk-brief',
          'Premium Derivatives Risk Brief',
          'Derivatives risk brief: Hyperliquid perp majors, funding-rate extremes with crowding flags, top open-interest markets and biggest Polymarket odds movers in one call. Use when checking crowded positioning and derivatives repricing risk before sizing a trade, instead of assembling funding, open-interest and prediction feeds separately. $0.25 USDC per call.',
          0.25, 'premium')
async def premium_derivatives_risk_brief():
    """Derivatives risk brief composite. $0.25 USDC per call."""
    return await _derivatives_risk_brief("polygon")

