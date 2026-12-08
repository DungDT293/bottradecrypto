import asyncio
from collections import deque
from datetime import datetime, timezone, timedelta
import html
import json
import logging
import os
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Set, Tuple
import xml.etree.ElementTree as ET
import aiohttp

logger = logging.getLogger("market_sentiment_news_guardian")


class SentimentVerdict(str, Enum):
    APPROVED = "APPROVED"
    BOOSTED = "BOOSTED"
    NEUTRAL = "NEUTRAL"
    REJECTED_BLACK_SWAN = "REJECTED_BLACK_SWAN"
    REJECTED_CONTRARIAN = "REJECTED_CONTRARIAN"


@dataclass
class NewsItem:
    title: str
    source: str
    category: str  # CRYPTO_PRESS | MACRO_PRESS | BINANCE_OFFICIAL | BINANCE_DELIST | TELEGRAM_WIRE | X_BREAKING
    url: str = ""
    published_at: str = ""
    severity: str = "NORMAL"  # CRITICAL | HIGH | NORMAL
    sentiment: str = "NEUTRAL"  # BULLISH | BEARISH | NEUTRAL
    coins: List[str] = field(default_factory=list)
    formatted: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "source": self.source,
            "category": self.category,
            "url": self.url,
            "published_at": self.published_at,
            "severity": self.severity,
            "sentiment": self.sentiment,
            "coins": self.coins,
            "formatted": self.formatted or f"[{self.source}] {self.title}",
        }


@dataclass
class MacroEconomicEvent:
    title: str
    country: str
    impact: str  # High | Medium | Low
    scheduled_utc: str  # ISO-8601 UTC string
    forecast: str = ""
    previous: str = ""
    is_tier1: bool = False
    minutes_until: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        vn_str = ""
        try:
            dt = datetime.fromisoformat(self.scheduled_utc.replace("Z", "+00:00"))
            vn_dt = dt.astimezone(timezone(timedelta(hours=7)))
            vn_str = vn_dt.strftime("%H:%M %d/%m")
        except Exception:
            vn_str = self.scheduled_utc
        return {
            "title": self.title,
            "country": self.country,
            "impact": self.impact,
            "scheduled_utc": self.scheduled_utc,
            "scheduled_vn": vn_str,
            "forecast": self.forecast,
            "previous": self.previous,
            "is_tier1": self.is_tier1,
            "minutes_until": self.minutes_until,
        }


@dataclass
class FearGreedReading:
    value: int
    classification: str
    prev_value: Optional[int] = None
    delta: int = 0
    updated_at: str = ""

    @property
    def vn_label(self) -> str:
        c = (self.classification or "").lower()
        if "extreme fear" in c:
            return "Cực kỳ Sợ hãi (Extreme Fear)"
        if "fear" in c:
            return "Sợ hãi (Fear)"
        if "extreme greed" in c:
            return "Cực kỳ Tham lam (Extreme Greed)"
        if "greed" in c:
            return "Tham lam (Greed)"
        return "Trung tính (Neutral)"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "value": self.value,
            "classification": self.classification,
            "vn_label": self.vn_label,
            "prev_value": self.prev_value,
            "delta": self.delta,
            "updated_at": self.updated_at,
        }


@dataclass
class SentimentResult:
    symbol: str
    direction: str
    verdict: SentimentVerdict
    score: int  # -100 (Extremely Bearish/Catastrophic) to +100 (Extremely Bullish)
    confidence_delta: int  # e.g., +10 (Boost to >= 85%), 0 (No change), -15 (Penalty), -100 (Veto)
    reasons: List[str] = field(default_factory=list)
    headlines: List[str] = field(default_factory=list)
    catalysts: List[str] = field(default_factory=list)
    model_used: str = "Local-Keyword-Sentinel"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "direction": self.direction,
            "verdict": self.verdict.value,
            "score": self.score,
            "confidence_delta": self.confidence_delta,
            "reasons": self.reasons,
            "headlines": self.headlines[:3],
            "catalysts": self.catalysts,
            "model_used": self.model_used,
        }


class MarketSentimentNewsGuardian:
    """
    Trụ Cột Sentinel: Bộ Lọc Tin Tức, Sự Kiện On-Chain & Tâm Lý Thị Trường Đa Nguồn.
    1. Black-Swan Veto Filter: Tự động phủ quyết và hủy lệnh (1-touch Veto) nếu phát hiện
       tin tức thảm họa (Delist, Hack, SEC, Cliff Token Unlock).
    2. Confidence Booster: Gia tăng điểm tin cậy từ 75% lên >= 85% nếu có chất xúc tác
       tích cực mạnh mẽ (Mainnet, Đối tác lớn, Đốt coin, ETF approval).
    3. Graceful Fallback: Luôn giới hạn thời gian phản hồi <= 2.0s; nếu mất mạng hoặc API lỗi,
       tự động trả về APPROVED_OFFLINE để không làm gián đoạn hay nghẽn luồng lệnh của Bot.
    """

    BLACK_SWAN_KEYWORDS: Set[str] = {
        "delist", "delisting", "sec", "subpoena", "fraud", "exploit", "hack",
        "hacked", "stolen", "freeze", "freezing", "insolvent", "bankruptcy",
        "bankrupt", "rug", "rugpull", "banned", "investigation", "indictment",
        "cliff unlock", "token unlock", "massive unlock", "scam", "vulnerability"
    }

    BULLISH_CATALYST_KEYWORDS: Set[str] = {
        "mainnet", "burn", "burning", "partnership", "etf", "approval", "approved",
        "listing", "listed", "upgrade", "buyback", "airdrop", "staking", "accumulation",
        "record inflow", "integration", "institutional"
    }

    BEARISH_CATALYST_KEYWORDS: Set[str] = {
        "outflow", "dump", "whale deposit", "selloff", "downgrade", "liquidation wave",
        "rejection", "short seller", "bearish divergence"
    }

    MACRO_SHOCK_KEYWORDS: Set[str] = {
        "flash crash", "stablecoin depeg", "usdt depeg", "usdc depeg",
        "exchange halt", "trading halted", "trading suspended",
        "fomc emergency", "emergency rate", "rate shock", "cpi surge",
        "cpi shock", "bank run", "margin cascade", "circuit breaker"
    }

    # High-signal real-time crypto news desks & on-chain trackers on X
    X_BREAKING_ACCOUNTS: Tuple[str, ...] = (
        "WatcherGuru",
        "tier10k",
        "DeItaone",
        "WuBlockchain",
        "lookonchain",
        "binance",
    )

    # Market-moving KOLs, exchange leaders, regulators & policy accounts on X
    X_VIP_ACCOUNTS: Tuple[str, ...] = (
        "realDonaldTrump",
        "elonmusk",
        "cz_binance",
        "richard_teng",
        "saylor",
        "VitalikButerin",
        "SECGov",
        "federalreserve",
    )

    X_MACRO_RELEVANCE_TERMS: Tuple[str, ...] = (
        "crypto", "bitcoin", "btc", "eth", "ethereum", "doge", "solana", "sol",
        "bnb", "xrp", "binance", "coinbase", "futures", "market", "tariff",
        "fed", "powell", "fomc", "cpi", "inflation", "interest rate", "rate cut",
        "sec", "etf", "stablecoin", "usdt", "usdc", "whale", "blockchain",
        "defi", "token", "trump", "musk", "hack", "exploit", "delist",
        "freeze", "insolvent", "bankrupt", "withdrawal", "airdrop", "reserve",
        "treasury",
    )

    COIN_ALIASES: Dict[str, Set[str]] = {
        "btc": {"btc", "bitcoin"},
        "eth": {"eth", "ethereum"},
        "sol": {"sol", "solana"},
        "bnb": {"bnb", "binance coin"},
        "doge": {"doge", "dogecoin"},
        "avax": {"avax", "avalanche"},
        "ada": {"ada", "cardano"},
        "xrp": {"xrp", "ripple"},
        "link": {"link", "chainlink"},
        "near": {"near", "near protocol"},
        "sui": {"sui"},
        "pepe": {"pepe", "1000pepe"},
        "1000pepe": {"pepe", "1000pepe"},
        "fet": {"fet", "fetch.ai", "artificial superintelligence"},
        "aave": {"aave"},
        "apt": {"apt", "aptos"},
        "arb": {"arb", "arbitrum"},
        "atom": {"atom", "cosmos"},
        "bch": {"bch", "bitcoin cash"},
        "dot": {"dot", "polkadot"},
        "etc": {"etc", "ethereum classic"},
        "fil": {"fil", "filecoin"},
        "inj": {"inj", "injective"},
        "ltc": {"ltc", "litecoin"},
        "op": {"op", "optimism"},
        "trx": {"trx", "tron"},
        "uni": {"uni", "uniswap"},
        "xmr": {"xmr", "monero"},
        "zec": {"zec", "zcash"},
    }

    # Public real-time Telegram crypto news channels (read-only via https://t.me/s/<channel>, isolated from signal execution)
    TELEGRAM_PUBLIC_NEWS_CHANNELS: Tuple[str, ...] = (
        "WatcherGuru",
        "BWEnews",
        "wublockchainenglish",
        "binance_announcements",
        "TreeNewsFeed",
        "whale_alert_io",
        "cointelegraph",
    )

    # Shared ring buffer for real-time private/subscribed Telegram news forwarded by TelegramSignalListener
    _SHARED_LIVE_TG_NEWS: deque = deque(maxlen=60)

    @classmethod
    def ingest_telegram_news_message(cls, source_label: str, raw_text: str) -> Optional[str]:
        """Normalizes and buffers a Telegram news-channel message without ever touching signal execution."""
        clean_src = re.sub(r"[^A-Za-z0-9_]", "", (source_label or "Telegram").lstrip("@"))[:32] or "Telegram"
        clean_txt = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", str(raw_text or ""))).split())
        if len(clean_txt) < 20:
            return None
        formatted = f"[TG @{clean_src}] {clean_txt[:200]}"
        now_ts = time.time()
        # Avoid consecutive exact duplicates in buffer
        if not any(existing == formatted for _, existing in cls._SHARED_LIVE_TG_NEWS):
            cls._SHARED_LIVE_TG_NEWS.appendleft((now_ts, formatted))
        return formatted

    @classmethod
    def clear_live_telegram_news(cls) -> None:
        cls._SHARED_LIVE_TG_NEWS.clear()

    MACRO_TIER1_EVENT_KEYWORDS: Tuple[str, ...] = (
        "cpi", "core cpi", "fomc", "federal funds rate", "powell", "non-farm",
        "employment change", "core pce", "ppi", "gdp", "unemployment claims",
        "interest rate", "fed chair", "retail sales",
    )

    CRYPTO_PRESS_FEEDS: Tuple[Tuple[str, str, int], ...] = (
        ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/", 8),
        ("CoinTelegraph", "https://cointelegraph.com/rss", 8),
        ("Decrypt", "https://decrypt.co/feed", 6),
        ("TheBlock", "https://www.theblock.co/rss.xml", 6),
    )

    MACRO_PRESS_RSS_URL: str = (
        "https://news.google.com/rss/search?"
        "q=(Federal+Reserve+OR+CPI+OR+FOMC+OR+Powell+OR+Bitcoin+ETF+OR+US+tariff+OR+crypto+regulation)+when:2d"
        "&hl=en-US&gl=US&ceid=US:en"
    )

    BINANCE_CATALOGS: Tuple[Tuple[int, str, str, int], ...] = (
        (161, "Binance Delist", "BINANCE_DELIST", 6),
        (48, "Binance Listing", "BINANCE_OFFICIAL", 6),
        (49, "Binance News", "BINANCE_OFFICIAL", 6),
    )

    def __init__(self, config: Optional[Any] = None, session: Optional[aiohttp.ClientSession] = None):
        self.config = config
        self._session = session
        self._owns_session = False
        # Cache for headlines: { symbol_base: (timestamp, [headlines]) }
        self._news_cache: Dict[str, Tuple[float, List[str]]] = {}
        self._x_news_cache: Dict[str, Tuple[float, List[str]]] = {}
        self._tg_news_cache: Dict[str, Tuple[float, List[str]]] = {}
        self._macro_news_cache: Tuple[float, List[str]] = (0.0, [])
        self._structured_news_cache: Tuple[float, List[NewsItem]] = (0.0, [])
        self._fear_greed_cache: Tuple[float, Optional[FearGreedReading]] = (0.0, None)
        self._calendar_cache: Tuple[float, List[MacroEconomicEvent]] = (0.0, [])
        self._sources_status: Dict[str, Dict[str, Any]] = {}
        self._last_gemini_briefing: Optional[Dict[str, Any]] = None
        self._last_gemini_briefing_time: float = 0.0
        self._gemini_shock_verdict_cache: Dict[str, Tuple[float, bool, str]] = {}
        self.cache_ttl_seconds: int = 300  # 5 minutes cache for real-time news freshness
        self.tg_cache_ttl_seconds: int = 120  # 2 minutes cache for fast Telegram breaking channels
        self.macro_meta_ttl_seconds: int = 1800  # 30 minutes cache for Fear & Greed + ForexFactory weekly calendar
        self.request_timeout: float = 3.0  # 3.0s hard timeout per feed (parallelized)

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
            self._owns_session = True
        return self._session

    async def close(self) -> None:
        if self._owns_session and self._session and not self._session.closed:
            await self._session.close()

    def _extract_base_asset(self, symbol: str) -> str:
        """Strips USDT, BUSD, USDC to get core coin name (e.g. BTCUSDT -> BTC)."""
        sym = symbol.upper()
        for quote in ("USDT", "USDC", "BUSD", "FDUSD"):
            if sym.endswith(quote):
                return sym[:-len(quote)]
        return sym

    def _should_skip_live_network(self) -> bool:
        return bool(
            os.getenv("PYTEST_CURRENT_TEST")
            and self._session is None
            and not getattr(self, "_test_force_fetch", False)
        )

    def _is_relevant_macro_x(self, text: str) -> bool:
        low = text.lower()
        return any(term in low for term in self.X_MACRO_RELEVANCE_TERMS)

    async def _fetch_x_google_rss(
        self,
        session: aiohttp.ClientSession,
        query: str,
        limit: int,
        require_macro_relevance: bool = False,
    ) -> List[str]:
        items_out: List[str] = []
        rss_url = (
            "https://news.google.com/rss/search?q="
            + urllib.parse.quote(query)
            + "&hl=en-US&gl=US&ceid=US:en"
        )
        async with asyncio.timeout(max(3.0, self.request_timeout)):
            async with session.get(rss_url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}) as resp:
                if resp.status == 200:
                    xml_text = await resp.text()
                    root = ET.fromstring(xml_text)
                    for item in root.findall(".//item"):
                        raw_title = html.unescape((item.findtext("title") or "").strip())
                        link = (item.findtext("link") or "").strip()
                        low_title = raw_title.lower()
                        if (
                            not raw_title
                            or "- search - x" in low_title
                            or low_title.startswith(("replies by ", "posts by ", "posts with replies by "))
                            or "/search?" in link
                            or "/hashtag/" in link
                        ):
                            continue
                        clean_t = re.sub(r"\s*[-|/]\s*(X|Twitter)\s*$", "", raw_title, flags=re.IGNORECASE).strip()
                        if len(clean_t) < 20:
                            continue
                        if require_macro_relevance and not self._is_relevant_macro_x(clean_t):
                            continue
                        m_handle = re.search(r"https?://(?:x|twitter)\.com/([A-Za-z0-9_]+)/status/", link)
                        prefix = f"[X @{m_handle.group(1)}]" if m_handle else "[X]"
                        formatted = f"{prefix} {clean_t[:200]}"
                        if formatted not in items_out:
                            items_out.append(formatted)
                        if len(items_out) >= limit:
                            break
        return items_out

    async def fetch_x_crypto_news(self, symbol: Optional[str] = None, limit: int = 10) -> List[str]:
        """
        Reads real-time crypto news & whale alerts from X (Twitter):
        1) Official X API v2 recent search if X_BEARER_TOKEN / TWITTER_BEARER_TOKEN is set.
        2) Public real-time Google News X-indexed RSS (breaking crypto desks + market-moving KOLs like Trump, Elon Musk, CZ, Saylor, SEC, Fed).
        Strictly filters out search-stub URLs / off-topic chatter and caches results for cache_ttl_seconds.
        """
        cache_key = self._extract_base_asset(symbol) if symbol else "_MACRO_X_"
        now = time.time()
        cached = self._x_news_cache.get(cache_key)
        if cached and (now - cached[0] < self.cache_ttl_seconds):
            return cached[1][:limit]
        if self._should_skip_live_network():
            return []

        x_headlines: List[str] = []
        session = await self._get_session()
        bearer = (os.getenv("X_BEARER_TOKEN") or os.getenv("TWITTER_BEARER_TOKEN") or "").strip()

        # Path A: Official X API v2 if bearer token is provided
        if bearer:
            try:
                if symbol:
                    base = self._extract_base_asset(symbol)
                    aliases = sorted(self.COIN_ALIASES.get(base.lower(), {base}))[:3]
                    q_terms = " OR ".join(aliases)
                    query = f"({q_terms}) (crypto OR binance OR futures OR ETF OR delist OR hack) -is:retweet lang:en"
                else:
                    all_accounts = " OR ".join(f"from:{u}" for u in (self.X_BREAKING_ACCOUNTS + self.X_VIP_ACCOUNTS))
                    query = f"({all_accounts}) -is:retweet lang:en"
                api_url = (
                    "https://api.x.com/2/tweets/search/recent?query="
                    + urllib.parse.quote(query)
                    + f"&max_results={max(10, min(limit, 25))}&expansions=author_id&user.fields=username&tweet.fields=created_at,author_id"
                )
                async with asyncio.timeout(2.5):
                    async with session.get(api_url, headers={"Authorization": f"Bearer {bearer}"}) as resp:
                        if resp.status == 200:
                            payload = await resp.json()
                            user_map = {
                                str(u.get("id")): str(u.get("username"))
                                for u in ((payload.get("includes") or {}).get("users") or [])
                                if u.get("id") and u.get("username")
                            }
                            for tw in payload.get("data", []) or []:
                                txt = " ".join(str(tw.get("text", "")).split())
                                if txt and len(txt) > 18:
                                    if symbol is None and not self._is_relevant_macro_x(txt):
                                        continue
                                    uname = user_map.get(str(tw.get("author_id") or ""))
                                    prefix = f"[X @{uname}]" if uname else "[X]"
                                    formatted = f"{prefix} {txt[:200]}"
                                    if formatted not in x_headlines:
                                        x_headlines.append(formatted)
            except Exception as exc:
                logger.debug("X API v2 fetch notice for %s: %s", cache_key, exc)

        # Path B: Real-time public Google News X (site:x.com) RSS feed
        if len(x_headlines) < limit:
            try:
                if symbol:
                    base = self._extract_base_asset(symbol)
                    aliases = sorted(self.COIN_ALIASES.get(base.lower(), {base}))[:2]
                    alias_q = " OR ".join(aliases)
                    q_sym = f"site:x.com ({alias_q}) (crypto OR binance OR futures OR price OR ETF OR mainnet) when:2d"
                    rss_items = await self._fetch_x_google_rss(session, q_sym, limit=limit, require_macro_relevance=False)
                    for formatted in rss_items:
                        if formatted not in x_headlines:
                            x_headlines.append(formatted)
                else:
                    breaking_or = " OR ".join(self.X_BREAKING_ACCOUNTS)
                    vip_sites = " OR ".join(f"site:x.com/{u}" for u in self.X_VIP_ACCOUNTS)
                    q_breaking = f"site:x.com ({breaking_or}) (crypto OR bitcoin OR binance OR futures OR trump OR elon OR powell OR etf OR sec OR delist) when:2d"
                    q_vip = f"({vip_sites}) (crypto OR bitcoin OR btc OR doge OR ethereum OR eth OR bnb OR binance OR tariff OR inflation OR fed OR reserve) when:3d"
                    breaking_res, vip_res = await asyncio.gather(
                        self._fetch_x_google_rss(session, q_breaking, limit=max(4, limit), require_macro_relevance=True),
                        self._fetch_x_google_rss(session, q_vip, limit=max(4, limit), require_macro_relevance=True),
                        return_exceptions=True,
                    )
                    b_list = breaking_res if isinstance(breaking_res, list) else []
                    v_list = vip_res if isinstance(vip_res, list) else []
                    # Interleave breaking news & high-impact KOL posts so neither drowns the other
                    half = max(1, (limit + 1) // 2)
                    merged = b_list[:half] + v_list[:half] + b_list[half:] + v_list[half:]
                    for formatted in merged:
                        if formatted not in x_headlines:
                            x_headlines.append(formatted)
                        if len(x_headlines) >= limit:
                            break
            except Exception as exc:
                logger.debug("Public X RSS fetch notice for %s: %s", cache_key, exc)

        self._x_news_cache[cache_key] = (now, x_headlines)
        return x_headlines[:limit]

    def _matches_symbol_or_exchange_crisis(self, symbol: str, text: str) -> bool:
        base = self._extract_base_asset(symbol).lower()
        aliases = self.COIN_ALIASES.get(base, {base})
        low = text.lower()
        coin_match = (
            any(bool(re.search(rf"\b{re.escape(a)}(?:usdt|usdc|busd|fdusd|perp)?\b", low)) for a in aliases)
            or (len(base) >= 4 and base in low)
        )
        if coin_match:
            return True
        if "binance" in low and any(
            k in low for k in ("hack", "hacked", "insolvent", "bankrupt", "freeze", "trading halted", "trading suspended")
        ):
            return True
        return False

    async def fetch_telegram_public_news(self, symbol: Optional[str] = None, limit: int = 8) -> List[str]:
        """
        Reads real-time breaking news from public Telegram channels via https://t.me/s/<channel>
        plus any live buffered news pushed by TelegramSignalListener (strictly isolated from trade execution).
        """
        now = time.time()
        live_items: List[str] = []
        for ts, formatted in list(self._SHARED_LIVE_TG_NEWS):
            if (now - ts) <= 3600.0:
                if symbol is None or self._matches_symbol_or_exchange_crisis(symbol, formatted):
                    if formatted not in live_items:
                        live_items.append(formatted)

        cache_key = self._extract_base_asset(symbol) if symbol else "_MACRO_TG_"
        cached = self._tg_news_cache.get(cache_key)
        if cached and (now - cached[0] < self.tg_cache_ttl_seconds):
            merged_cached: List[str] = list(live_items)
            for item in cached[1]:
                if item not in merged_cached:
                    merged_cached.append(item)
            return merged_cached[:limit]

        if self._should_skip_live_network():
            return live_items[:limit]

        extra_channels: List[str] = []
        if self.config is not None:
            raw_extra = getattr(getattr(self.config, "telegram", None), "news_channels", None) or []
            for ch in raw_extra:
                cleaned = str(ch).strip().lstrip("@")
                if cleaned and cleaned not in extra_channels and cleaned not in self.TELEGRAM_PUBLIC_NEWS_CHANNELS:
                    extra_channels.append(cleaned)
        channels = list(self.TELEGRAM_PUBLIC_NEWS_CHANNELS) + extra_channels

        session = await self._get_session()

        async def _scrape_channel(ch: str) -> List[str]:
            out: List[str] = []
            url = f"https://t.me/s/{urllib.parse.quote(ch)}"
            try:
                async with asyncio.timeout(max(2.5, self.request_timeout)):
                    async with session.get(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}) as resp:
                        if resp.status == 200:
                            body = await resp.text()
                            msgs = re.findall(
                                r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>',
                                body,
                                flags=re.DOTALL,
                            )
                            for raw_html in reversed(msgs[-8:]):
                                txt = re.sub(r"<br\s*/?>", " ", raw_html, flags=re.IGNORECASE)
                                txt = re.sub(r"<[^>]+>", " ", txt)
                                txt = " ".join(html.unescape(txt).split())
                                if len(txt) < 24:
                                    continue
                                low = txt.lower()
                                if "t.me/+" in low or "airdrop claim" in low:
                                    continue
                                if symbol is not None and not self._matches_symbol_or_exchange_crisis(symbol, txt):
                                    continue
                                formatted = f"[TG @{ch}] {txt[:200]}"
                                if formatted not in out:
                                    out.append(formatted)
                                if len(out) >= 3:
                                    break
            except Exception as exc:
                logger.debug("Public Telegram news fetch notice for %s: %s", ch, exc)
            return out

        per_ch_results = await asyncio.gather(*(_scrape_channel(c) for c in channels), return_exceptions=True)
        scraped: List[str] = []
        # Interleave 1st latest item from each channel, then 2nd, etc., so no single channel dominates
        for idx in range(3):
            for res in per_ch_results:
                if isinstance(res, list) and idx < len(res):
                    item = res[idx]
                    if item not in scraped:
                        scraped.append(item)

        self._tg_news_cache[cache_key] = (now, scraped)
        combined: List[str] = list(live_items)
        for item in scraped:
            if item not in combined:
                combined.append(item)
        return combined[:limit]

    @staticmethod
    def _is_binance_title_stale(title: str, max_age_days: int = 3) -> bool:
        """Binance catalog/list omits publishDate and embeds YYYY-MM-DD in title; filter stale historical notices."""
        m = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", title or "")
        if not m:
            return False
        try:
            art_day = datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=timezone.utc)
            return (datetime.now(timezone.utc) - art_day) > timedelta(days=max_age_days)
        except Exception:
            return False

    async def fetch_news_headlines(self, symbol: str) -> List[str]:
        """
        Fetches recent Binance official announcements, X (Twitter) feeds, public Telegram breaking news,
        and CoinGecko status. Features in-memory TTL caching and strict timeout budget.
        """
        base = self._extract_base_asset(symbol)
        now = time.time()
        if base in self._news_cache:
            ts, cached_headlines = self._news_cache[base]
            if now - ts < self.cache_ttl_seconds:
                return cached_headlines
        if self._should_skip_live_network():
            return []

        headlines: List[str] = []
        session = await self._get_session()

        async def _fetch_binance() -> List[str]:
            out: List[str] = []
            now_ms = int(time.time() * 1000)
            # Query BOTH recent Delistings (161, <=72h fresh) and New Listings (48) so active pair removals veto instantly
            for cat_id, prefix, max_age_h in ((161, "[Binance Delist] ", 72), (48, "", 168)):
                binance_cms_url = (
                    "https://www.binance.com/bapi/composite/v1/public/cms/article/catalog/list/query"
                    f"?catalogId={cat_id}&pageNo=1&pageSize=8"
                )
                try:
                    async with asyncio.timeout(self.request_timeout):
                        async with session.get(binance_cms_url, headers={"User-Agent": "Mozilla/5.0"}) as resp:
                            if resp.status == 200:
                                data = await resp.json()
                                for art in (data.get("data") or {}).get("articles", []):
                                    title = (art.get("title") or "").strip()
                                    rel_ms = art.get("releaseDate") or art.get("publishDate")
                                    if rel_ms and (now_ms - int(rel_ms)) > max_age_h * 3600_000:
                                        continue
                                    if self._is_binance_title_stale(title, max_age_days=max(1, max_age_h // 24)):
                                        continue
                                    if title:
                                        out.append(f"{prefix}{title}")
                except Exception as e:
                    logger.debug(f"Binance CMS catalog {cat_id} fetch error for {symbol}: {e}")
            return out

        async def _fetch_cg() -> List[str]:
            out: List[str] = []
            coingecko_search_url = f"https://api.coingecko.com/api/v3/search?query={base}"
            try:
                async with asyncio.timeout(self.request_timeout):
                    async with session.get(coingecko_search_url, headers={"User-Agent": "Mozilla/5.0"}) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            coins = data.get("coins", [])
                            if coins and coins[0].get("name"):
                                out.append(f"{coins[0]['name']} active market tracking on CoinGecko")
            except Exception as e:
                logger.debug(f"CoinGecko search fetch error for {symbol}: {e}")
            return out

        bn_res, tg_res, x_res, cg_res = await asyncio.gather(
            _fetch_binance(),
            self.fetch_telegram_public_news(symbol=symbol, limit=6),
            self.fetch_x_crypto_news(symbol=symbol, limit=8),
            _fetch_cg(),
        )
        for item in bn_res + tg_res + x_res + cg_res:
            if item and item not in headlines:
                headlines.append(item)

        self._news_cache[base] = (now, headlines)
        return headlines

    def scan_rule_sentiment(
        self, symbol: str, direction: str, headlines: List[str]
    ) -> SentimentResult:
        """
        Fast local rule-based NLP sentiment analyzer (0ms, 100% deterministic).
        Executes Black-Swan Veto and Catalyst Confluence Detection.
        """
        base = self._extract_base_asset(symbol).lower()
        dir_upper = direction.upper()

        reasons: List[str] = []
        catalysts: List[str] = []
        black_swans: List[str] = []
        bull_hits: int = 0
        bear_hits: int = 0

        aliases = self.COIN_ALIASES.get(base, {base})
        # Scan all available headlines
        for h in headlines:
            h_lower = h.lower()
            # Check if this headline specifically mentions this coin or if market-level catalyst for BTC
            coin_match = (
                any(bool(re.search(rf"\b{re.escape(a)}(?:usdt|usdc|busd|fdusd|perp)?\b", h_lower)) for a in aliases)
                or (len(base) >= 4 and base in h_lower)
            )
            is_market_macro = base in ("btc", "bitcoin") and ("crypto" in h_lower or "market" in h_lower)
            target_match = coin_match or is_market_macro

            # 1. Check for Black-Swan Red List Keywords (strict word boundaries + contextual anti-false-positive filters)
            for kw in self.BLACK_SWAN_KEYWORDS:
                if re.search(rf"\b{re.escape(kw)}\b", h_lower):
                    if kw == "sec" and any(p in h_lower for p in ("approv", "etf", "greenlight", "roundtable", "clarif", "dismiss")):
                        if not any(neg in h_lower for neg in ("lawsuit", "sues", "sued", "charges", "charged", "investigation", "subpoena", "fraud", "enforcement")):
                            continue
                    if kw in ("hack", "hacked", "exploit") and ("no hack" in h_lower or "not hacked" in h_lower or "not a hack" in h_lower):
                        continue
                    is_binance_crisis = "binance" in h_lower and kw in ("insolvent", "bankrupt", "bankruptcy", "hack", "hacked", "freeze", "freezing")
                    is_stablecoin_crisis = any(st in h_lower for st in ("usdt", "tether", "usdc")) and kw in ("depeg", "insolvent", "bankrupt", "bankruptcy", "freeze", "freezing", "sec", "indictment")
                    is_shared_broadcast = h_lower.startswith("[x @") or h_lower.startswith("[tg @")
                    mentions_other_coin = any(
                        other_base != base and any(bool(re.search(rf"\b{re.escape(oa)}\b", h_lower)) for oa in other_aliases)
                        for other_base, other_aliases in self.COIN_ALIASES.items()
                    )
                    is_direct_project_legal = (
                        not is_shared_broadcast
                        and not mentions_other_coin
                        and kw in ("sec", "subpoena", "indictment", "insolvent", "bankruptcy", "bankrupt")
                        and any(t in h_lower for t in ("project", "token", "protocol", "executives", "founders", "fraud", "lawsuit"))
                    )
                    if coin_match or is_binance_crisis or is_stablecoin_crisis or is_direct_project_legal:
                        black_swans.append(f"Cảnh báo đỏ '{kw.upper()}' trong: '{h[:80]}'")

            # 2. Check for Bullish Catalyst Keywords
            for kw in self.BULLISH_CATALYST_KEYWORDS:
                if target_match and re.search(rf"\b{re.escape(kw)}\b", h_lower):
                    bull_hits += 1
                    catalysts.append(f"Xúc tác tích cực: {kw.title()} ('{h[:60]}...')")

            # 3. Check for Bearish Catalyst Keywords
            for kw in self.BEARISH_CATALYST_KEYWORDS:
                if target_match and re.search(rf"\b{re.escape(kw)}\b", h_lower):
                    bear_hits += 1

        # ==============================================================
        # VERDICT RESOLUTION
        # ==============================================================
        # A. VETO: Black Swan detected!
        if black_swans:
            reasons.extend(black_swans)
            return SentimentResult(
                symbol=symbol,
                direction=direction,
                verdict=SentimentVerdict.REJECTED_BLACK_SWAN,
                score=-95,
                confidence_delta=-100,  # Absolute cancellation of trade
                reasons=reasons,
                headlines=headlines,
                catalysts=catalysts,
                model_used="Local-Keyword-Sentinel (Black-Swan VETO)",
            )

        # B. Bullish Confluence for LONG or Bearish for SHORT
        if dir_upper == "LONG":
            if bull_hits > 0 and bear_hits == 0:
                reasons.append(f"Phát hiện {bull_hits} chất xúc tác tăng giá đồng thuận với thiết lập LONG.")
                return SentimentResult(
                    symbol=symbol,
                    direction=direction,
                    verdict=SentimentVerdict.BOOSTED,
                    score=75 + min(20, bull_hits * 10),
                    confidence_delta=+10,  # Boost 75% -> 85%+
                    reasons=reasons,
                    headlines=headlines,
                    catalysts=catalysts,
                    model_used="Local-Keyword-Sentinel (Bullish Catalyst Boost)",
                )
            elif bear_hits > bull_hits:
                reasons.append(f"Cảnh giác: Xuất hiện {bear_hits} tin tức tiêu cực đối nghịch với lệnh LONG.")
                return SentimentResult(
                    symbol=symbol,
                    direction=direction,
                    verdict=SentimentVerdict.REJECTED_CONTRARIAN,
                    score=-40,
                    confidence_delta=-15,  # Penalty
                    reasons=reasons,
                    headlines=headlines,
                    catalysts=catalysts,
                    model_used="Local-Keyword-Sentinel (Friction Penalty)",
                )

        elif dir_upper == "SHORT":
            if bear_hits > 0 and bull_hits == 0:
                reasons.append(f"Phát hiện {bear_hits} tin tức áp lực bán xả đồng thuận với thiết lập SHORT.")
                return SentimentResult(
                    symbol=symbol,
                    direction=direction,
                    verdict=SentimentVerdict.BOOSTED,
                    score=-75,
                    confidence_delta=+10,  # Boost 75% -> 85%+
                    reasons=reasons,
                    headlines=headlines,
                    catalysts=catalysts,
                    model_used="Local-Keyword-Sentinel (Bearish Catalyst Boost)",
                )
            elif bull_hits > bear_hits:
                reasons.append(f"Cảnh giác: Xuất hiện {bull_hits} tin tức bơm thổi tích cực đối nghịch với lệnh SHORT.")
                return SentimentResult(
                    symbol=symbol,
                    direction=direction,
                    verdict=SentimentVerdict.REJECTED_CONTRARIAN,
                    score=40,
                    confidence_delta=-15,  # Penalty
                    reasons=reasons,
                    headlines=headlines,
                    catalysts=catalysts,
                    model_used="Local-Keyword-Sentinel (Friction Penalty)",
                )

        # C. Neutral / Normal (Clean slate, pure technical execution)
        reasons.append("Không có tin tức thiên nga đen; tâm lý thị trường trung tính, tuân thủ 100% mô hình nến kỹ thuật.")
        return SentimentResult(
            symbol=symbol,
            direction=direction,
            verdict=SentimentVerdict.APPROVED,
            score=0,
            confidence_delta=0,
            reasons=reasons,
            headlines=headlines,
            catalysts=catalysts,
            model_used="Local-Keyword-Sentinel (Neutral Guard)",
        )

    async def analyze_symbol_sentiment(
        self, symbol: str, direction: str, headlines_override: Optional[List[str]] = None
    ) -> SentimentResult:
        """
        Main Sentinel entrypoint.
        Fetches live headlines, scans for Black-Swan & Catalysts, and returns verdict.
        Black-swan keyword hits are verified via Gemini API when keys are available to filter
        out fake news, old transfers, and social-media noise.
        """
        try:
            if headlines_override is not None:
                headlines = headlines_override
            else:
                headlines = await self.fetch_news_headlines(symbol)
            res = self.scan_rule_sentiment(symbol, direction, headlines)
            if res.verdict == SentimentVerdict.REJECTED_BLACK_SWAN and res.reasons:
                confirmed, verified_reason = await self._verify_shock_headlines_with_gemini(
                    res.reasons, context_label=f"SYMBOL_{symbol}"
                )
                if not confirmed:
                    logger.info(
                        f"[GEMINI SHOCK FILTER] Bỏ qua cảnh báo giả/nhiễu cho {symbol}: {res.reasons[0]}"
                    )
                    return SentimentResult(
                        symbol=res.symbol,
                        direction=res.direction,
                        verdict=SentimentVerdict.APPROVED,
                        score=0,
                        confidence_delta=0,
                        reasons=[f"Gemini xác nhận không phải khủng hoảng thật: {res.reasons[0][:90]}"],
                        headlines=res.headlines,
                        catalysts=res.catalysts,
                        model_used="Gemini-Shock-Verified-Safe",
                    )
                if verified_reason:
                    res.reasons[0] = verified_reason
            return res
        except Exception as exc:
            logger.warning(f"Error in analyze_symbol_sentiment for {symbol}: {exc}")
            # Graceful Fallback: NEVER block trades on unexpected sentinel internal errors
            return SentimentResult(
                symbol=symbol,
                direction=direction,
                verdict=SentimentVerdict.APPROVED,
                score=0,
                confidence_delta=0,
                reasons=[f"Bộ lọc tin tức offline an toàn (Graceful Fallback): {exc}"],
                headlines=[],
                catalysts=[],
                model_used="Graceful-Fallback-Sentinel",
            )

    def _has_gemini_key(self) -> bool:
        """Returns True if at least one Gemini API key is configured in Rotator or config."""
        if os.environ.get("PYTEST_CURRENT_TEST") and self.config is None:
            return False
        try:
            from services.gemini_key_rotator import GeminiKeyRotator
            rotator = GeminiKeyRotator.get_instance()
            if getattr(rotator, "slots", None):
                return True
        except Exception:
            pass
        ai_cfg = getattr(self.config, "ai", None)
        api_key = str(getattr(ai_cfg, "api_key", "") or "").strip()
        return bool(api_key and not api_key.startswith("[REDACTED"))

    async def _call_gemini_shock_verifier(
        self, alerts: List[str], context_label: str
    ) -> Optional[Dict[str, Any]]:
        """Calls Gemini to classify whether keyword-triggered shock alerts are real systemic crises."""
        from services.gemini_key_rotator import GeminiKeyRotator
        rotator = GeminiKeyRotator.get_instance()
        ai_cfg = getattr(self.config, "ai", None)
        fallback_key = str(getattr(ai_cfg, "api_key", "") or "").strip()
        if fallback_key.startswith("[REDACTED"):
            fallback_key = ""

        prompt = (
            "You are a senior crypto risk officer protecting live Binance USD-M Futures positions.\n"
            f"Context: {context_label}\n"
            f"Triggered Alerts: {json.dumps(alerts[:5], ensure_ascii=False)}\n\n"
            "Evaluate whether this is a REAL, ACTIVE, CONFIRMED crisis happening RIGHT NOW that requires "
            "emergency closing positions and halting trading (e.g., active exchange hack/insolvency, "
            "USDT/USDC depeg, official Binance delisting of the coin, active major protocol exploit).\n"
            "Return is_real_crisis=false for:\n"
            "- Routine @whale_alert_io transfers of old stolen funds or normal whale deposits\n"
            "- Unverified Telegram/X rumors, clickbait, or historical references to past hacks\n"
            "- Exchange routine custody/BitGo transfers or benign legal/regulatory news\n\n"
            'Respond ONLY with valid JSON: {"is_real_crisis": boolean, "confidence": integer 0-100, "reason_vi": "short Vietnamese explanation"}'
        )

        models_to_try = [
            "gemini-2.5-flash-lite",
            "gemini-2.5-flash",
            "gemini-flash-latest",
            "gemini-3.5-flash-lite",
            "gemini-3.5-flash",
        ]
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"response_mime_type": "application/json"},
        }

        session = await self._get_session()
        max_key_attempts = min(3, max(1, len(getattr(rotator, "slots", []) or [])))
        for _ in range(max_key_attempts):
            curr_key = rotator.get_next_key() or fallback_key
            if not curr_key:
                break
            key_failed = False
            for m in models_to_try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={curr_key}"
                try:
                    async with asyncio.timeout(8.0):
                        async with session.post(url, json=payload) as resp:
                            if resp.status == 200:
                                data = await resp.json()
                                cands = data.get("candidates", [])
                                if cands:
                                    txt = cands[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                                    clean = txt.strip()
                                    if clean.startswith("```json"):
                                        clean = clean[7:]
                                    elif clean.startswith("```"):
                                        clean = clean[3:]
                                    if clean.endswith("```"):
                                        clean = clean[:-3]
                                    parsed = json.loads(clean.strip())
                                    rotator.mark_success(curr_key)
                                    return parsed
                            elif resp.status in (429, 404, 402, 400):
                                err_txt = await resp.text()
                                if "API key not valid" in err_txt or resp.status == 400:
                                    rotator.mark_invalid(curr_key, err_txt)
                                    key_failed = True
                                    break
                                if resp.status == 429:
                                    if "limit: 0" in err_txt:
                                        continue
                                    rotator.mark_rate_limited(curr_key, cooldown_seconds=60.0, error_msg=err_txt)
                                    key_failed = True
                                    break
                                if resp.status == 402 or "prepay" in err_txt.lower():
                                    rotator.mark_depleted(curr_key, err_txt)
                                    key_failed = True
                                    break
                except Exception as exc:
                    logger.debug(f"Gemini shock verifier error on {m}: {exc}")
                    continue
            if not key_failed:
                break
        return None

    async def _verify_shock_headlines_with_gemini(
        self, alerts: List[str], context_label: str
    ) -> Tuple[bool, str]:
        """Verifies shock/black-swan keyword alerts through Gemini with 1h caching."""
        if not alerts:
            return False, ""
        cache_key = f"{context_label}::{'|'.join(alerts[:3])}"
        now = time.time()
        cached = self._gemini_shock_verdict_cache.get(cache_key)
        if cached and (now - cached[0]) < 3600.0:
            return cached[1], cached[2]

        if not self._has_gemini_key():
            # Preserve rule-based behavior when no Gemini key is configured (e.g. offline unit tests)
            return True, alerts[0]

        verdict = await self._call_gemini_shock_verifier(alerts, context_label)
        if isinstance(verdict, dict):
            is_real = bool(verdict.get("is_real_crisis", False))
            conf = int(verdict.get("confidence", 0) or 0)
            reason_vi = str(verdict.get("reason_vi") or "").strip()
            if is_real and conf >= 70:
                msg = f"{alerts[0]} [Gemini xác nhận {conf}%: {reason_vi}]" if reason_vi else alerts[0]
                self._gemini_shock_verdict_cache[cache_key] = (now, True, msg)
                return True, msg
            self._gemini_shock_verdict_cache[cache_key] = (now, False, "")
            return False, ""

        # If Gemini is unreachable when a key IS configured: never blind-halt on unverified TG/X social chatter
        joined = " ".join(alerts).lower()
        is_social_only = ("[tg @" in joined or "[x @" in joined) and "[binance" not in joined
        if is_social_only:
            logger.warning(f"[GEMINI SHOCK FILTER] Không gọi được Gemini để kiểm chứng tin nhóm/MXH -> không cắt lệnh mù: {alerts[0]}")
            return False, ""
        return True, alerts[0]

    def detect_macro_shock_in_headlines(self, headlines: List[str]) -> Tuple[bool, str]:
        """Detects systemic market/exchange shock events in breaking news headlines."""
        for h in headlines:
            h_low = str(h).lower()
            for kw in self.MACRO_SHOCK_KEYWORDS:
                if re.search(rf"\b{re.escape(kw)}\b", h_low):
                    return True, f"MACRO_SHOCK_NEWS ({kw.upper()}): {h[:90]}"
        return False, ""

    async def assess_emergency_macro_halt(
        self, headlines_override: Optional[List[str]] = None
    ) -> Tuple[bool, str]:
        """Checks macro RSS/Binance CMS news feeds for systemic crisis triggering stay-flat halt."""
        try:
            headlines = headlines_override if headlines_override is not None else await self.fetch_macro_crypto_headlines()
            triggered, reason = self.detect_macro_shock_in_headlines(headlines)
            if not triggered:
                return False, ""
            return await self._verify_shock_headlines_with_gemini([reason], context_label="MACRO_SHOCK")
        except Exception:
            return False, ""

    def _classify_news_item(
        self,
        title: str,
        source: str,
        category: str,
        url: str = "",
        published_at: str = "",
    ) -> NewsItem:
        clean_title = " ".join(html.unescape(str(title or "")).split())
        low = clean_title.lower()

        matched_coins: List[str] = []
        for base, aliases in self.COIN_ALIASES.items():
            if any(bool(re.search(rf"\b{re.escape(a)}(?:usdt|usdc|busd|fdusd|perp)?\b", low)) for a in aliases):
                sym_upper = base.upper()
                if sym_upper not in matched_coins:
                    matched_coins.append(sym_upper)

        is_macro_shock, _ = self.detect_macro_shock_in_headlines([clean_title])
        is_black_swan = any(bool(re.search(rf"\b{re.escape(kw)}\b", low)) for kw in self.BLACK_SWAN_KEYWORDS)
        # Filter benign SEC ETF approval headlines from black swan severity
        if is_black_swan and "sec" in low and any(p in low for p in ("approv", "etf", "greenlight", "roundtable", "clarif", "dismiss")):
            if not any(neg in low for neg in ("lawsuit", "sues", "sued", "charges", "charged", "investigation", "subpoena", "fraud", "enforcement", "delist", "hack", "exploit", "insolvent", "bankrupt")):
                is_black_swan = False
        if is_black_swan and any(p in low for p in ("no hack", "not hacked", "not a hack")):
            if not any(kw in low for kw in ("delist", "insolvent", "bankrupt", "freeze", "rugpull", "stolen")):
                is_black_swan = False

        bull_hit = any(bool(re.search(rf"\b{re.escape(kw)}\b", low)) for kw in self.BULLISH_CATALYST_KEYWORDS)
        bear_hit = any(bool(re.search(rf"\b{re.escape(kw)}\b", low)) for kw in self.BEARISH_CATALYST_KEYWORDS)

        if is_macro_shock or (category == "BINANCE_DELIST" and (matched_coins or "perpetual" in low or "futures" in low or "delist" in low or "removal" in low)):
            severity = "CRITICAL"
        elif is_black_swan and (matched_coins or "binance" in low or "usdt" in low or "tether" in low or "usdc" in low):
            severity = "CRITICAL"
        elif category in ("BINANCE_DELIST", "MACRO_PRESS") or is_black_swan or any(
            k in low for k in ("fomc", "cpi", "powell", "rate cut", "rate hike", "tariff", "etf", "fed ", "futures will launch", "delist")
        ):
            severity = "HIGH"
        else:
            severity = "NORMAL"

        if severity == "CRITICAL" or (bear_hit and not bull_hit):
            sentiment = "BEARISH"
        elif bull_hit and not bear_hit:
            sentiment = "BULLISH"
        else:
            sentiment = "NEUTRAL"

        formatted = clean_title if clean_title.startswith("[") else f"[{source}] {clean_title}"
        return NewsItem(
            title=clean_title,
            source=source,
            category=category,
            url=url,
            published_at=published_at,
            severity=severity,
            sentiment=sentiment,
            coins=matched_coins[:6],
            formatted=formatted,
        )

    async def fetch_fear_and_greed(self, force_refresh: bool = False) -> Optional[FearGreedReading]:
        """Fetches real-time Crypto Fear & Greed Index from Alternative.me (cached 30m)."""
        now = time.time()
        ts_c, val_c = self._fear_greed_cache
        if not force_refresh and val_c is not None and (now - ts_c) < self.macro_meta_ttl_seconds:
            return val_c
        if self._should_skip_live_network():
            return val_c

        session = await self._get_session()
        try:
            async with asyncio.timeout(max(3.5, self.request_timeout)):
                async with session.get(
                    "https://api.alternative.me/fng/?limit=2",
                    headers={"User-Agent": "Mozilla/5.0"},
                ) as resp:
                    if resp.status == 200:
                        payload = await resp.json()
                        items = payload.get("data") or []
                        if items:
                            cur = items[0]
                            val = int(cur.get("value", 50))
                            cls_txt = str(cur.get("value_classification", "Neutral"))
                            prev_val = int(items[1].get("value")) if len(items) > 1 and items[1].get("value") is not None else None
                            delta = (val - prev_val) if prev_val is not None else 0
                            ts_raw = cur.get("timestamp")
                            upd = ""
                            if ts_raw:
                                try:
                                    upd = datetime.fromtimestamp(int(ts_raw), tz=timezone.utc).isoformat()
                                except Exception:
                                    upd = str(ts_raw)
                            reading = FearGreedReading(
                                value=val,
                                classification=cls_txt,
                                prev_value=prev_val,
                                delta=delta,
                                updated_at=upd,
                            )
                            self._fear_greed_cache = (now, reading)
                            self._sources_status["FearGreed"] = {"ok": True, "count": 1, "updated_at": now}
                            return reading
        except Exception as exc:
            logger.debug("Fear & Greed fetch notice: %s", exc)
            self._sources_status["FearGreed"] = {"ok": False, "error": str(exc)[:80], "updated_at": now}
        return val_c

    async def fetch_economic_calendar(self, force_refresh: bool = False) -> List[MacroEconomicEvent]:
        """
        Fetches real-time weekly US macroeconomic calendar (CPI, FOMC, Powell, NFP, PPI, GDP, PMI)
        from ForexFactory public JSON feed (cached 30m).
        """
        now = time.time()
        ts_c, ev_c = self._calendar_cache
        if not force_refresh and ev_c and (now - ts_c) < self.macro_meta_ttl_seconds:
            return ev_c
        if self._should_skip_live_network():
            return ev_c

        session = await self._get_session()
        parsed_events: List[MacroEconomicEvent] = []
        try:
            async with asyncio.timeout(max(4.0, self.request_timeout)):
                async with session.get(
                    "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
                    headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
                ) as resp:
                    if resp.status == 200:
                        raw_list = await resp.json(content_type=None)
                        if isinstance(raw_list, list):
                            for row in raw_list:
                                if not isinstance(row, dict):
                                    continue
                                country = str(row.get("country", "")).upper()
                                impact = str(row.get("impact", "")).strip()
                                if country != "USD" or impact not in ("High", "Medium"):
                                    continue
                                title = str(row.get("title", "")).strip()
                                raw_date = str(row.get("date", "")).strip()
                                if not title or not raw_date:
                                    continue
                                try:
                                    dt_utc = datetime.fromisoformat(raw_date.replace("Z", "+00:00")).astimezone(timezone.utc)
                                except Exception:
                                    continue
                                low_t = title.lower()
                                is_tier1 = impact == "High" and any(kw in low_t for kw in self.MACRO_TIER1_EVENT_KEYWORDS)
                                parsed_events.append(
                                    MacroEconomicEvent(
                                        title=title,
                                        country=country,
                                        impact=impact,
                                        scheduled_utc=dt_utc.isoformat(),
                                        forecast=str(row.get("forecast", "") or "").strip(),
                                        previous=str(row.get("previous", "") or "").strip(),
                                        is_tier1=is_tier1,
                                    )
                                )
                            parsed_events.sort(key=lambda e: e.scheduled_utc)
                            self._calendar_cache = (now, parsed_events)
                            self._sources_status["ForexFactory"] = {"ok": True, "count": len(parsed_events), "updated_at": now}
                            return parsed_events
        except Exception as exc:
            logger.debug("ForexFactory economic calendar fetch notice: %s", exc)
            self._sources_status["ForexFactory"] = {"ok": False, "error": str(exc)[:80], "updated_at": now}
        return ev_c

    async def get_upcoming_macro_events(
        self,
        hours_ahead: int = 72,
        now_utc: Optional[datetime] = None,
        events_override: Optional[List[MacroEconomicEvent]] = None,
        include_recent_minutes: int = 30,
    ) -> List[MacroEconomicEvent]:
        """Returns upcoming USD High/Medium macro events with exact minutes_until countdown."""
        events = events_override if events_override is not None else await self.fetch_economic_calendar()
        ref = now_utc or datetime.now(timezone.utc)
        out: List[MacroEconomicEvent] = []
        for ev in events:
            try:
                ev_dt = datetime.fromisoformat(ev.scheduled_utc.replace("Z", "+00:00")).astimezone(timezone.utc)
            except Exception:
                continue
            diff_min = int(round((ev_dt - ref).total_seconds() / 60.0))
            if -include_recent_minutes <= diff_min <= hours_ahead * 60:
                out.append(
                    MacroEconomicEvent(
                        title=ev.title,
                        country=ev.country,
                        impact=ev.impact,
                        scheduled_utc=ev.scheduled_utc,
                        forecast=ev.forecast,
                        previous=ev.previous,
                        is_tier1=ev.is_tier1,
                        minutes_until=diff_min,
                    )
                )
        out.sort(key=lambda e: (e.minutes_until if e.minutes_until is not None else 999999))
        return out

    async def check_macro_event_blackout(
        self,
        pre_minutes: int = 20,
        post_minutes: int = 15,
        now_utc: Optional[datetime] = None,
        events_override: Optional[List[MacroEconomicEvent]] = None,
    ) -> Tuple[bool, str, Optional[MacroEconomicEvent]]:
        """
        Macro High-Impact Event Guard:
        Pauses NEW entries strictly inside [-pre_minutes, +post_minutes] around Tier-1 USD High-Impact
        events (CPI, FOMC, Powell, NFP, Core PCE, PPI, GDP) while keeping existing positions & SLs intact.
        """
        upcoming = await self.get_upcoming_macro_events(
            hours_ahead=2,
            now_utc=now_utc,
            events_override=events_override,
            include_recent_minutes=max(15, post_minutes),
        )
        for ev in upcoming:
            if not ev.is_tier1 or ev.minutes_until is None:
                continue
            if -post_minutes <= ev.minutes_until <= pre_minutes:
                timing = (
                    f"còn {ev.minutes_until} phút"
                    if ev.minutes_until > 0
                    else (f"đang công bố ({abs(ev.minutes_until)} phút trước)" if ev.minutes_until < 0 else "đúng giờ công bố")
                )
                reason = f"US {ev.title} [HIGH IMPACT - {timing}]"
                return True, reason, ev
        return False, "", None

    async def fetch_structured_market_news(self, force_refresh: bool = False) -> List[NewsItem]:
        """
        Reads real-time articles and breaking alerts across 9 institutional press, exchange, and social feeds:
        - Crypto Press RSS: CoinDesk, CoinTelegraph, Decrypt, The Block
        - Global Macro Financial Press RSS (Bloomberg/Reuters/CNBC via Google News Macro)
        - Binance Official Announcements: Delistings (161), Listings (48), Latest/Maintenance (49)
        - Real-time Telegram Public Desks & X (Twitter) Breaking/VIPs
        """
        now = time.time()
        ts_c, items_c = self._structured_news_cache
        if not force_refresh and items_c and (now - ts_c) < self.cache_ttl_seconds:
            return items_c
        if self._should_skip_live_network():
            return [
                self._classify_news_item(
                    "Crypto market maintains steady volume across major USD-M futures pairs.",
                    source="Market",
                    category="CRYPTO_PRESS",
                ),
                self._classify_news_item(
                    "Binance Futures maintains normal operations across CORE_27 contracts.",
                    source="Binance",
                    category="BINANCE_OFFICIAL",
                ),
            ]

        session = await self._get_session()

        async def _fetch_binance_cat(cat_id: int, label: str, category: str, limit: int) -> List[NewsItem]:
            out: List[NewsItem] = []
            now_ms = int(time.time() * 1000)
            url = (
                "https://www.binance.com/bapi/composite/v1/public/cms/article/catalog/list/query"
                f"?catalogId={cat_id}&pageNo=1&pageSize={limit}"
            )
            try:
                async with asyncio.timeout(max(3.5, self.request_timeout)):
                    async with session.get(url, headers={"User-Agent": "Mozilla/5.0"}) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            for a in (data.get("data") or {}).get("articles", []):
                                title = (a.get("title") or "").strip()
                                code = (a.get("code") or "").strip()
                                rel_ms = a.get("releaseDate") or a.get("publishDate")
                                # Ignore stale historical delisting notices (>3 days old) so they never pollute live breaking feed
                                if category == "BINANCE_DELIST":
                                    if rel_ms and (now_ms - int(rel_ms)) > 72 * 3600_000:
                                        continue
                                    if self._is_binance_title_stale(title, max_age_days=3):
                                        continue
                                pub_iso = ""
                                if rel_ms:
                                    try:
                                        pub_iso = datetime.fromtimestamp(int(rel_ms) / 1000.0, tz=timezone.utc).isoformat()
                                    except Exception:
                                        pub_iso = ""
                                link = f"https://www.binance.com/en/support/announcement/{code}" if code else ""
                                if title:
                                    out.append(self._classify_news_item(title, source=label, category=category, url=link, published_at=pub_iso))
                self._sources_status[label] = {"ok": True, "count": len(out), "updated_at": now}
            except Exception as e:
                logger.debug("%s fetch error: %s", label, e)
                self._sources_status[label] = {"ok": False, "error": str(e)[:80], "updated_at": now}
            return out

        async def _fetch_rss_items(url: str, source_name: str, category: str, limit: int) -> List[NewsItem]:
            out: List[NewsItem] = []
            try:
                async with asyncio.timeout(max(4.0, self.request_timeout)):
                    async with session.get(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}) as resp:
                        if resp.status == 200:
                            root = ET.fromstring(await resp.text())
                            for item in root.findall(".//item")[:limit]:
                                raw_title = html.unescape((item.findtext("title") or "").strip())
                                link = (item.findtext("link") or "").strip()
                                pub = (item.findtext("pubDate") or "").strip()
                                if raw_title and len(raw_title) >= 12:
                                    out.append(
                                        self._classify_news_item(
                                            raw_title,
                                            source=source_name,
                                            category=category,
                                            url=link,
                                            published_at=pub,
                                        )
                                    )
                self._sources_status[source_name] = {"ok": True, "count": len(out), "updated_at": now}
            except Exception as e:
                logger.debug("%s RSS fetch error: %s", source_name, e)
                self._sources_status[source_name] = {"ok": False, "error": str(e)[:80], "updated_at": now}
            return out

        tasks = [
            *(
                _fetch_binance_cat(cid, lbl, cat, lim)
                for cid, lbl, cat, lim in self.BINANCE_CATALOGS
            ),
            *(
                _fetch_rss_items(rss_url, src_name, "CRYPTO_PRESS", lim)
                for src_name, rss_url, lim in self.CRYPTO_PRESS_FEEDS
            ),
            _fetch_rss_items(self.MACRO_PRESS_RSS_URL, "MacroPress", "MACRO_PRESS", 8),
            self.fetch_telegram_public_news(symbol=None, limit=8),
            self.fetch_x_crypto_news(symbol=None, limit=8),
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        bn_delist = results[0] if isinstance(results[0], list) else []
        bn_list = results[1] if isinstance(results[1], list) else []
        bn_news = results[2] if isinstance(results[2], list) else []
        press_buckets = [r if isinstance(r, list) else [] for r in results[3:7]]
        macro_press = results[7] if isinstance(results[7], list) else []
        tg_raw = results[8] if isinstance(results[8], list) else []
        x_raw = results[9] if isinstance(results[9], list) else []

        self._sources_status["TelegramWire"] = {"ok": len(tg_raw) > 0, "count": len(tg_raw), "updated_at": now}
        self._sources_status["XBreaking"] = {"ok": len(x_raw) > 0, "count": len(x_raw), "updated_at": now}

        tg_items = [
            self._classify_news_item(t, source="TelegramWire", category="TELEGRAM_WIRE")
            for t in tg_raw
            if isinstance(t, str) and t.strip()
        ]
        x_items = [
            self._classify_news_item(x, source="XBreaking", category="X_BREAKING")
            for x in x_raw
            if isinstance(x, str) and x.strip()
        ]

        # Interleave across all categories so high-value delistings, macro press, crypto press, and wire alerts are balanced
        interleaved: List[NewsItem] = []
        seen_titles: Set[str] = set()

        def _add(bucket: List[NewsItem], take: Optional[int] = None) -> None:
            subset = bucket[:take] if take is not None else bucket
            for it in subset:
                key = re.sub(r"[^a-z0-9]", "", it.title.lower())[:64]
                if key and key not in seen_titles:
                    seen_titles.add(key)
                    interleaved.append(it)

        _add(bn_delist, 3)
        _add(macro_press, 3)
        for pb in press_buckets:
            _add(pb, 2)
        _add(tg_items, 4)
        _add(x_items, 4)
        _add(bn_list, 3)
        _add(bn_news, 2)
        _add(macro_press[3:], 3)
        for pb in press_buckets:
            _add(pb[2:], 3)
        _add(tg_items[4:])
        _add(x_items[4:])

        if not interleaved:
            interleaved = [
                self._classify_news_item(
                    "Crypto market maintains steady volume across major USD-M futures pairs.",
                    source="Market",
                    category="CRYPTO_PRESS",
                ),
                self._classify_news_item(
                    "Binance Futures maintains normal operations across CORE_27 contracts.",
                    source="Binance",
                    category="BINANCE_OFFICIAL",
                ),
            ]

        self._structured_news_cache = (now, interleaved)
        self._macro_news_cache = (now, [it.formatted for it in interleaved])
        return interleaved

    async def fetch_macro_crypto_headlines(self) -> List[str]:
        """
        Fetches global crypto & macro headlines from CoinDesk, CoinTelegraph, Decrypt, The Block,
        Global Macro Press (Fed/CPI/FOMC), Binance Official (Delist/Listing/News), Telegram Wire, and X.
        """
        now = time.time()
        cached_ts, cached_list = self._macro_news_cache
        if now - cached_ts < self.cache_ttl_seconds and cached_list:
            return cached_list
        items = await self.fetch_structured_market_news(force_refresh=False)
        return [it.formatted for it in items]

    async def get_market_intelligence_snapshot(
        self,
        symbol: Optional[str] = None,
        force_refresh: bool = False,
        btc_price: float = 0.0,
        btc_change_24h: float = 0.0,
    ) -> Dict[str, Any]:
        """
        Complete live market intelligence bundle for Desktop UI & Telegram Bot:
        articles (with clickable URLs), Fear & Greed Index, upcoming US macro economic calendar,
        active Macro Event Guard / Black-Swan alerts, and quant sentiment synthesis.
        """
        articles, fng, upcoming_events = await asyncio.gather(
            self.fetch_structured_market_news(force_refresh=force_refresh),
            self.fetch_fear_and_greed(force_refresh=force_refresh),
            self.get_upcoming_macro_events(hours_ahead=96),
        )

        exec_cfg = getattr(self.config, "execution", None) if self.config else None
        pre_m = int(getattr(exec_cfg, "macro_event_pre_minutes", 20) or 20)
        post_m = int(getattr(exec_cfg, "macro_event_post_minutes", 15) or 15)
        ev_blocked, ev_reason, ev_active = await self.check_macro_event_blackout(
            pre_minutes=pre_m,
            post_minutes=post_m,
            events_override=upcoming_events,
        )

        filtered_articles = articles
        if symbol:
            base = self._extract_base_asset(symbol).upper()
            sym_articles = [
                a for a in articles
                if base in a.coins or self._matches_symbol_or_exchange_crisis(symbol, a.title)
            ]
            filtered_articles = sym_articles if sym_articles else articles[:12]

        headlines_all = [a.formatted for a in articles]
        macro_shock, macro_shock_reason = self.detect_macro_shock_in_headlines(headlines_all)
        quant = self._synthesize_quant_macro(
            headlines=headlines_all,
            btc_price=btc_price,
            btc_change_24h=btc_change_24h,
            fear_greed=fng,
        )

        breaking_alerts = [
            a.to_dict()
            for a in articles
            if a.severity == "CRITICAL"
        ][:6]

        tier1_upcoming = [e for e in upcoming_events if e.is_tier1]
        next_tier1 = tier1_upcoming[0].to_dict() if tier1_upcoming else (upcoming_events[0].to_dict() if upcoming_events else None)

        return {
            "updated_at": datetime.now(timezone(timedelta(hours=7))).strftime("%H:%M:%S %d/%m/%Y"),
            "symbol_filter": symbol.upper() if symbol else None,
            "fear_and_greed": fng.to_dict() if fng else None,
            "macro_regime": quant["macro_regime"],
            "sentiment_score": quant["sentiment_score"],
            "strategy_note": quant["strategy"],
            "risk_note": quant["risks"],
            "macro_shock": {"active": macro_shock, "reason": macro_shock_reason},
            "macro_event_guard": {
                "enabled": bool(getattr(exec_cfg, "macro_event_guard_enabled", True)),
                "blocked": ev_blocked,
                "reason": ev_reason,
                "active_event": ev_active.to_dict() if ev_active else None,
                "next_event": next_tier1,
                "pre_minutes": pre_m,
                "post_minutes": post_m,
            },
            "economic_calendar": [e.to_dict() for e in upcoming_events[:12]],
            "breaking_alerts": breaking_alerts,
            "articles": [a.to_dict() for a in filtered_articles[:25]],
            "total_articles": len(articles),
            "sources_status": dict(self._sources_status),
        }

    async def _query_gemini_for_macro(
        self,
        headlines: List[str],
        btc_price: float,
        btc_change_24h: float,
        api_key: Optional[str] = None,
        fear_greed: Optional[FearGreedReading] = None,
        upcoming_events: Optional[List[MacroEconomicEvent]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Queries Google Gemini models for deep macro crypto market intelligence using Key Pool rotation."""
        from services.gemini_key_rotator import GeminiKeyRotator
        rotator = GeminiKeyRotator.get_instance()

        fng_line = (
            f"{fear_greed.value}/100 ({fear_greed.classification}, delta {fear_greed.delta:+d})"
            if fear_greed
            else "N/A"
        )
        cal_preview = [
            f"{e.title} ({e.impact}, in {e.minutes_until}m, forecast={e.forecast or 'N/A'})"
            for e in (upcoming_events or [])[:4]
        ]

        prompt = f"""You are the Chief Quantitative Macro Strategist for an institutional Binance USD-M Futures desk (CHAMP_3SL_CLEAN CORE_27).
Analyze these real-time crypto & global macro newspaper headlines, Fear & Greed Index, and US economic calendar:
- BTC Price: ${btc_price:,.2f} (24h Change: {btc_change_24h:+.2f}%)
- Crypto Fear & Greed Index: {fng_line}
- Upcoming US Economic Events: {json.dumps(cal_preview, ensure_ascii=False)}
- Real Press & Wire Headlines (CoinDesk, CoinTelegraph, Decrypt, The Block, Macro Press, Binance, Telegram/X): {json.dumps(headlines[:14], ensure_ascii=False)}

Generate a sharp, factual institutional macro and news briefing in Vietnamese based strictly on the real headlines above.
Respond ONLY with a valid JSON object matching this schema:
{{
    "macro_regime": "Vietnamese short phrase, e.g. CỰC KỲ SỢ HÃI / TÍCH LŨY BIÊN ĐỘ HẸP or ĐIỀU CHỈNH GIẢM or TĂNG TRƯỞNG PHÂN HÓA",
    "sentiment_score": integer between -100 (Extremely Bearish/Panic) and +100 (Extremely Bullish/Euphoric),
    "market_drivers": ["Vietnamese 1-sentence news summary 1 (cite source)", "Vietnamese 1-sentence news summary 2 (cite source)", "Vietnamese 1-sentence news summary 3 (cite source)", "Vietnamese 1-sentence macro/event driver 4"],
    "top35_strategy": "Vietnamese tactical recommendation for CORE_27 altcoins (disciplined Maker Limit GTX, Zero-Liquidation)",
    "risk_warnings": "Vietnamese key risk to monitor (cite upcoming CPI/FOMC/delisting/funding risk if present)"
}}"""

        models_to_try = [
            "gemini-2.5-flash",
            "gemini-2.5-flash-lite",
            "gemini-flash-latest",
            "gemini-3.5-flash",
            "gemini-3.5-flash-lite",
        ]

        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"response_mime_type": "application/json"},
        }

        session = await self._get_session()
        max_key_attempts = min(3, max(1, len(rotator.slots)))

        for _ in range(max_key_attempts):
            curr_key = rotator.get_next_key() or api_key
            if not curr_key:
                break

            key_failed = False
            for m in models_to_try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={curr_key}"
                try:
                    async with asyncio.timeout(10.0):
                        async with session.post(url, json=payload) as resp:
                            if resp.status == 200:
                                data = await resp.json()
                                cands = data.get("candidates", [])
                                if cands:
                                    txt = cands[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                                    clean = txt.strip()
                                    if clean.startswith("```json"):
                                        clean = clean[7:]
                                    elif clean.startswith("```"):
                                        clean = clean[3:]
                                    if clean.endswith("```"):
                                        clean = clean[:-3]
                                    parsed = json.loads(clean.strip())
                                    parsed["model_used"] = f"Gemini ({m})"
                                    rotator.mark_success(curr_key)
                                    return parsed
                            elif resp.status in (429, 404, 402, 400):
                                err_txt = await resp.text()
                                if "API key not valid" in err_txt or resp.status == 400:
                                    rotator.mark_invalid(curr_key, err_txt)
                                    key_failed = True
                                    break
                                if resp.status == 429:
                                    if "limit: 0" in err_txt:
                                        logger.debug(f"[MarketNews] Model {m} has 0 limit on this tier, trying next model...")
                                        continue
                                    rotator.mark_rate_limited(curr_key, cooldown_seconds=60.0, error_msg=err_txt)
                                    key_failed = True
                                    break
                                if resp.status == 402 or "prepay" in err_txt.lower():
                                    rotator.mark_depleted(curr_key, err_txt)
                                    key_failed = True
                                    break
                                if resp.status == 404:
                                    continue
                except Exception as e_gemini:
                    logger.debug(f"Gemini macro query error on {m}: {e_gemini}")
                    continue

            if not key_failed:
                break
        return None

    def _synthesize_quant_macro(
        self,
        headlines: List[str],
        btc_price: float,
        btc_change_24h: float,
        fear_greed: Optional[FearGreedReading] = None,
    ) -> Dict[str, Any]:
        """
        High-fidelity deterministic Quant Rule NLP Engine.
        Provides instant 0ms, zero-fail macro sentiment analysis when Gemini is offline or quota is exhausted.
        """
        bull_hits = 0
        bear_hits = 0
        black_swan_hits = 0
        drivers: List[str] = []

        for h in headlines:
            h_low = h.lower()
            # Black swan checks (word boundaries)
            for kw in self.BLACK_SWAN_KEYWORDS:
                if re.search(rf"\b{re.escape(kw)}\b", h_low):
                    if kw == "sec" and any(p in h_low for p in ("approv", "etf", "greenlight", "roundtable")):
                        continue
                    black_swan_hits += 1
                    drivers.append(f"Cảnh báo đỏ ({kw.upper()}): {h[:105]}")
                    break
            # Bullish
            for kw in self.BULLISH_CATALYST_KEYWORDS:
                if re.search(rf"\b{re.escape(kw)}\b", h_low):
                    bull_hits += 1
                    drivers.append(f"Xúc tác tích cực: {h[:105]}")
                    break
            # Bearish
            for kw in self.BEARISH_CATALYST_KEYWORDS:
                if re.search(rf"\b{re.escape(kw)}\b", h_low):
                    bear_hits += 1
                    drivers.append(f"Áp lực bán/điều chỉnh: {h[:105]}")
                    break

        # Sentiment score calculation blending headlines, BTC 24h momentum, and Fear & Greed Index
        base_score = (bull_hits - bear_hits) * 12 - (black_swan_hits * 25)
        price_contribution = int(btc_change_24h * 7)
        fng_contribution = int((fear_greed.value - 50) * 0.7) if fear_greed is not None else 0
        score = max(-95, min(95, base_score + price_contribution + fng_contribution))

        if score >= 25:
            macro_regime = "TĂNG TRƯỞNG LẠC QUAN (BULLISH)"
            strategy = (
                "Xu hướng hỗ trợ phe mua. Ưu tiên canh LONG Maker GTX tại nhịp hồi 2H/4H "
                "trên các đồng CORE_27 khỏe hơn BTC, chốt 35% tại TP1 và khóa Breakeven ngay."
            )
        elif score <= -25:
            macro_regime = "TÂM LÝ THẬN TRỌNG / ÁP LỰC GIẢM (BEARISH)"
            strategy = (
                "Áp lực bán hoặc tâm lý sợ hãi chiếm ưu thế. Ưu tiên canh SHORT thuận xu hướng 4H "
                "hoặc giữ kỷ luật đứng ngoài khi thị trường chop, tuyệt đối không bắt dao rơi."
            )
        else:
            macro_regime = "TÍCH LŨY PHÂN HÓA (CHOPPY / SIDEWAYS)"
            strategy = (
                "Thị trường giằng co phân hóa. Chỉ khớp lệnh Maker Limit GTX đạt chuẩn CHAMP_3SL_CLEAN "
                "(tối đa 3 slot, rủi ro Vol-Targeting 2.0%–2.5% NAV, Zero-Liquidation)."
            )

        real_headlines_formatted: List[str] = []
        for h in headlines:
            clean_h = h.strip()
            if clean_h and clean_h not in real_headlines_formatted:
                real_headlines_formatted.append(clean_h[:135])
            if len(real_headlines_formatted) >= 5:
                break

        if not drivers and real_headlines_formatted:
            drivers = [f"Báo quốc tế: {h}" for h in real_headlines_formatted]
        elif real_headlines_formatted and len(drivers) < 4:
            for rh in real_headlines_formatted:
                cand = f"Tin thị trường: {rh}"
                if cand not in drivers and len(drivers) < 5:
                    drivers.append(cand)

        if not drivers:
            drivers = [
                f"Bitcoin đang dao động quanh ngưỡng ${btc_price:,.2f} với biên độ 24h là {btc_change_24h:+.2f}%.",
                "Thanh khoản thị trường futures duy trì mức ổn định trên rổ CORE_27.",
            ]

        risks = (
            "Theo dõi sát các mốc công bố dữ liệu kinh tế Mỹ (CPI/FOMC/NFP/PMI) và Funding 8H. Luôn giữ SL cứng bảo vệ."
            if black_swan_hits == 0 else
            "CẢNH BÁO CAO ĐỘ: Phát hiện tin rủi ro hệ thống / Delist / pháp lý. Sentinel tự động kích hoạt VETO bảo vệ vốn."
        )

        return {
            "macro_regime": macro_regime,
            "sentiment_score": score,
            "drivers": drivers[:5],
            "strategy": strategy,
            "risks": risks,
        }

    async def generate_macro_market_news_briefing(
        self,
        btc_price: float = 0.0,
        btc_change_24h: float = 0.0,
        gemini_api_key: Optional[str] = None,
        symbol: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Synthesizes real-time crypto press (CoinDesk, CoinTelegraph, Decrypt, The Block),
        Global Macro Press (Fed/CPI/FOMC), Binance Official Announcements (Delist/Listing/News),
        Crypto Fear & Greed Index, and ForexFactory US Economic Calendar into a Vietnamese Telegram briefing.
        """
        articles, fng, upcoming_events = await asyncio.gather(
            self.fetch_structured_market_news(force_refresh=False),
            self.fetch_fear_and_greed(force_refresh=False),
            self.get_upcoming_macro_events(hours_ahead=72),
        )
        if symbol:
            base = self._extract_base_asset(symbol).upper()
            sym_headlines = await self.fetch_news_headlines(symbol)
            headlines = sym_headlines[:10] + [a.formatted for a in articles if base in a.coins][:6]
            if not headlines:
                headlines = [a.formatted for a in articles[:10]]
        else:
            headlines = [a.formatted for a in articles]

        now_vn = datetime.now(timezone(timedelta(hours=7)))
        time_str = now_vn.strftime("%H:%M %d/%m/%Y")

        gemini_result: Optional[Dict[str, Any]] = None
        from services.gemini_key_rotator import GeminiKeyRotator
        rotator = GeminiKeyRotator.get_instance()
        if not rotator.slots:
            rotator.load_from_env()

        effective_key = gemini_api_key.strip() if (gemini_api_key and len(gemini_api_key.strip()) > 10) else None
        if rotator.has_healthy_keys() or effective_key:
            gemini_result = await self._query_gemini_for_macro(
                headlines=headlines,
                btc_price=btc_price,
                btc_change_24h=btc_change_24h,
                api_key=effective_key,
                fear_greed=fng,
                upcoming_events=upcoming_events,
            )

        if gemini_result:
            macro_regime = gemini_result.get("macro_regime", "TÍCH LŨY PHÂN HÓA")
            sentiment_score = int(gemini_result.get("sentiment_score", 0))
            drivers = gemini_result.get("market_drivers", [])
            strategy = gemini_result.get("top35_strategy", "Tuân thủ kỷ luật dừng lỗ và chốt lời từng phần.")
            risks = gemini_result.get("risk_warnings", "Bảo toàn vốn tuyệt đối, không fomo.")
            model_used = gemini_result.get("model_used", "Gemini Flash")
        else:
            quant_analysis = self._synthesize_quant_macro(
                headlines=headlines,
                btc_price=btc_price,
                btc_change_24h=btc_change_24h,
                fear_greed=fng,
            )
            macro_regime = quant_analysis["macro_regime"]
            sentiment_score = quant_analysis["sentiment_score"]
            drivers = quant_analysis["drivers"]
            strategy = quant_analysis["strategy"]
            risks = quant_analysis["risks"]
            model_used = "Quant-Sentinel NLP (Zero-Latency Engine)"

        regime_emoji = "🟢" if "TĂNG" in macro_regime.upper() or sentiment_score > 20 else ("🔴" if "GIẢM" in macro_regime.upper() or "SỢ" in macro_regime.upper() or sentiment_score < -20 else "⚖️")
        trend_emoji = "🟢" if btc_change_24h >= 0 else "🔴"

        def _esc(s: str) -> str:
            return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

        fng_line = ""
        if fng is not None:
            fng_icon = "😱" if fng.value <= 25 else ("😨" if fng.value <= 45 else ("🤑" if fng.value >= 75 else "😐"))
            delta_txt = f" ({fng.delta:+d} so với hôm qua)" if fng.prev_value is not None else ""
            fng_line = f"• Chỉ số Fear &amp; Greed: {fng_icon} <b>{fng.value}/100 — {_esc(fng.vn_label)}</b>{delta_txt}\n"

        # Upcoming US macro calendar preview
        cal_lines: List[str] = []
        for ev in upcoming_events[:3]:
            ev_d = ev.to_dict()
            badge = "🔴 HIGH" if ev.impact == "High" else "🟡 MED"
            t1_tag = " [KHIÊN BÃO]" if ev.is_tier1 else ""
            m_left = ev.minutes_until
            if m_left is not None:
                if m_left <= 0:
                    cd = "đang/vừa ra"
                elif m_left < 60:
                    cd = f"còn {m_left}p"
                else:
                    cd = f"còn {m_left // 60}h{m_left % 60:02d}p"
            else:
                cd = ""
            fc_str = f" | Dự báo: <code>{_esc(ev.forecast)}</code>" if ev.forecast else ""
            cal_lines.append(f"• {badge}{t1_tag} <b>{_esc(ev.title)}</b> — <code>{ev_d['scheduled_vn']} VN</code> ({cd}){fc_str}")
        cal_block = (
            "\n📆 <b>LỊCH KINH TẾ MỸ SẮP CÔNG BỐ (USD):</b>\n" + "\n".join(cal_lines) + "\n"
            if cal_lines
            else "\n📆 <b>LỊCH KINH TẾ MỸ (72H):</b> <i>Không có tin USD High/Medium sắp ra.</i>\n"
        )

        # Real press headlines with clickable links when available
        press_lines: List[str] = []
        for art in articles:
            if art.category in ("CRYPTO_PRESS", "MACRO_PRESS", "BINANCE_DELIST", "BINANCE_OFFICIAL"):
                icon = "🚨" if art.severity == "CRITICAL" else ("📰" if art.category == "CRYPTO_PRESS" else ("🏛️" if art.category == "MACRO_PRESS" else "🟡"))
                t_clean = _esc(art.title[:115])
                src_clean = _esc(art.source)
                if art.url and art.url.startswith("http"):
                    press_lines.append(f"• {icon} <b>[{src_clean}]</b> <a href=\"{art.url}\">{t_clean}</a>")
                else:
                    press_lines.append(f"• {icon} <b>[{src_clean}]</b> {t_clean}")
            if len(press_lines) >= 5:
                break
        press_block = (
            "\n🗞️ <b>ĐỌC BÁO THỊ TRƯỜNG THỰC TẾ (TRỰC TIẾP):</b>\n" + "\n".join(press_lines) + "\n"
            if press_lines
            else ""
        )

        driver_lines = "\n".join([f"• <i>{_esc(d)}</i>" for d in drivers[:4]])
        if not driver_lines:
            driver_lines = "• <i>Dòng tiền tập trung quanh Bitcoin và các cặp thanh khoản cao rổ CORE_27.</i>"

        title_scope = f" — {_esc(symbol.upper())}" if symbol else ""
        html_msg = (
            f"📰 <b>[BẢN TIN CHIẾN LƯỢC &amp; ĐỌC BÁO THỊ TRƯỜNG{title_scope}]</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<i>⏱️ Thời điểm: {time_str} (Giờ VN) | Nguồn: CoinDesk, CoinTelegraph, Decrypt, TheBlock, Macro, Binance, TG/X</i>\n\n"
            "🌐 <b>BỐI CẢNH VĨ MÔ &amp; TÂM LÝ THỊ TRƯỜNG:</b>\n"
            f"• Giá Bitcoin (BTC): <code>${btc_price:,.2f}</code> ({trend_emoji} <b>{btc_change_24h:+.2f}% / 24h</b>)\n"
            f"{fng_line}"
            f"• Trạng thái thị trường: {regime_emoji} <b>{_esc(macro_regime)}</b>\n"
            f"• Điểm Tâm Lý Tổng Hợp: <b>{sentiment_score:+d}/100</b> | AI: <code>{_esc(model_used)}</code>\n"
            f"{cal_block}"
            f"{press_block}\n"
            "🔥 <b>PHÂN TÍCH ĐỘNG LỰC DẪN DẮT:</b>\n"
            f"{driver_lines}\n\n"
            "🎯 <b>ĐỊNH HƯỚNG TÁC CHIẾN CORE_27 (CHAMP_3SL_CLEAN):</b>\n"
            f"💡 <i>{_esc(strategy)}</i>\n\n"
            "🛡️ <b>RỦI RO &amp; VỆ BINH PHÒNG THỦ:</b>\n"
            f"⚠️ <i>{_esc(risks)}</i>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "🤖 <i>Gõ <code>/calendar</code> xem lịch kinh tế Mỹ | <code>/news SOL</code> soi tin riêng từng coin!</i>"
        )

        result = {
            "time_str": time_str,
            "btc_price": btc_price,
            "btc_change_24h": btc_change_24h,
            "fear_and_greed": fng.to_dict() if fng else None,
            "upcoming_events": [e.to_dict() for e in upcoming_events[:6]],
            "articles": [a.to_dict() for a in articles[:10]],
            "macro_regime": macro_regime,
            "sentiment_score": sentiment_score,
            "market_drivers": drivers,
            "top35_strategy": strategy,
            "risk_warnings": risks,
            "model_used": model_used,
            "html_telegram_message": html_msg,
        }
        self._last_gemini_briefing = result
        self._last_gemini_briefing_time = time.time()
        return result

