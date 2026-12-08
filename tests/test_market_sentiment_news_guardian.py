import pytest
from services.market_sentiment_news_guardian import (
    MarketSentimentNewsGuardian,
    SentimentVerdict,
)


@pytest.mark.asyncio
async def test_black_swan_veto_delist():
    guardian = MarketSentimentNewsGuardian()
    headlines = [
        "Binance Will Delist DOGEUSDT and Several Margin Pairs on October 25",
        "Market rallies across major cryptocurrencies",
    ]
    res = await guardian.analyze_symbol_sentiment("DOGEUSDT", "LONG", headlines_override=headlines)
    assert res.verdict == SentimentVerdict.REJECTED_BLACK_SWAN
    assert res.confidence_delta == -100
    assert any("DELIST" in r for r in res.reasons)
    await guardian.close()


@pytest.mark.asyncio
async def test_black_swan_veto_sec_or_hack():
    guardian = MarketSentimentNewsGuardian()
    headlines = [
        "SEC launches formal investigation into SOL foundation operations",
        "Solana network processing high transaction volume",
    ]
    res = await guardian.analyze_symbol_sentiment("SOLUSDT", "LONG", headlines_override=headlines)
    assert res.verdict == SentimentVerdict.REJECTED_BLACK_SWAN
    assert res.confidence_delta == -100
    assert any("SEC" in r or "INVESTIGATION" in r for r in res.reasons)
    await guardian.close()


@pytest.mark.asyncio
async def test_bullish_catalyst_confidence_boost():
    guardian = MarketSentimentNewsGuardian()
    headlines = [
        "Ethereum layer 2 announces mainnet upgrade and major institutional partnership",
        "ETH daily active wallets reach all-time high",
    ]
    res = await guardian.analyze_symbol_sentiment("ETHUSDT", "LONG", headlines_override=headlines)
    assert res.verdict == SentimentVerdict.BOOSTED
    assert res.confidence_delta == 10
    assert res.score >= 75
    assert len(res.catalysts) > 0
    await guardian.close()


@pytest.mark.asyncio
async def test_bearish_catalyst_short_boost():
    guardian = MarketSentimentNewsGuardian()
    headlines = [
        "Massive whale deposit causes selloff fear across AVAX holders",
        "AVAX faces resistance at 10 dollar level",
    ]
    res = await guardian.analyze_symbol_sentiment("AVAXUSDT", "SHORT", headlines_override=headlines)
    assert res.verdict == SentimentVerdict.BOOSTED
    assert res.confidence_delta == 10
    assert res.score <= -75
    await guardian.close()


@pytest.mark.asyncio
async def test_contrarian_news_penalty():
    guardian = MarketSentimentNewsGuardian()
    # Good news while trying to SHORT
    headlines = [
        "BTC breaks resistance following major ETF approval and record institutional inflow",
    ]
    res = await guardian.analyze_symbol_sentiment("BTCUSDT", "SHORT", headlines_override=headlines)
    assert res.verdict == SentimentVerdict.REJECTED_CONTRARIAN
    assert res.confidence_delta == -15
    await guardian.close()


@pytest.mark.asyncio
async def test_neutral_news_pure_technical_approval():
    guardian = MarketSentimentNewsGuardian()
    headlines = [
        "Crypto market trades sideways in quiet weekend session",
        "Global stock futures tick slightly higher",
    ]
    res = await guardian.analyze_symbol_sentiment("NEARUSDT", "LONG", headlines_override=headlines)
    assert res.verdict == SentimentVerdict.APPROVED
    assert res.confidence_delta == 0
    await guardian.close()


@pytest.mark.asyncio
async def test_graceful_fallback_on_empty_or_error():
    guardian = MarketSentimentNewsGuardian()
    # No headlines available (e.g. offline)
    res = await guardian.analyze_symbol_sentiment("PEPEUSDT", "LONG", headlines_override=[])
    assert res.verdict == SentimentVerdict.APPROVED
    assert res.confidence_delta == 0
    await guardian.close()


@pytest.mark.asyncio
async def test_gemini_dismisses_false_positive_whale_alert_hack(monkeypatch):
    class DummyCfg:
        class ai:
            api_key = "test-key"

    guardian = MarketSentimentNewsGuardian(config=DummyCfg())
    monkeypatch.setattr(guardian, "_has_gemini_key", lambda: True)

    async def fake_verify(alerts, context_label):
        return {"is_real_crisis": False, "confidence": 92, "reason_vi": "Chỉ là chuyển ví cũ, không phải hack mới."}

    monkeypatch.setattr(guardian, "_call_gemini_shock_verifier", fake_verify)
    headlines = [
        "[TG @whale_alert_io] 11,997 $ETH (19,232,770 USD) of stolen funds transferred (hack)",
    ]
    res = await guardian.analyze_symbol_sentiment("ETHUSDT", "SHORT", headlines_override=headlines)
    assert res.verdict == SentimentVerdict.APPROVED
    halt, _ = await guardian.assess_emergency_macro_halt(
        headlines_override=["[TG @whale_alert_io] Binance hack rumor unverified"]
    )
    assert halt is False
    await guardian.close()


@pytest.mark.asyncio
async def test_gemini_confirms_real_crisis_and_fails_open_on_unverified_tg(monkeypatch):
    guardian = MarketSentimentNewsGuardian()
    monkeypatch.setattr(guardian, "_has_gemini_key", lambda: True)

    async def fake_real(alerts, context_label):
        return {"is_real_crisis": True, "confidence": 95, "reason_vi": "Sàn bị tấn công thật."}

    monkeypatch.setattr(guardian, "_call_gemini_shock_verifier", fake_real)
    halt, reason = await guardian.assess_emergency_macro_halt(
        headlines_override=["[CoinDesk] Confirmed usdt depeg and trading halted across major exchanges"]
    )
    assert halt is True
    assert "Gemini xác nhận 95%" in reason

    # Clear cache and test API outage on [TG @...] social headline -> must NOT blind-halt
    guardian._gemini_shock_verdict_cache.clear()

    async def fake_none(alerts, context_label):
        return None

    monkeypatch.setattr(guardian, "_call_gemini_shock_verifier", fake_none)
    halt_tg, _ = await guardian.assess_emergency_macro_halt(
        headlines_override=["[TG @cointelegraph] Rumor of usdt depeg circulating on social media"]
    )
    assert halt_tg is False
    await guardian.close()


