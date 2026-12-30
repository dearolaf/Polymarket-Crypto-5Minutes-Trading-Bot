"""Regression tests for v6.1.0 predictor, multi-asset env, P&L, and log parsing."""
from __future__ import annotations

from decimal import Decimal

import pytest

from easy_app.stats import compute_stats, parse_log_line, trades_to_table


def test_parse_log_line_result():
    line = (
        "slug_start_ts=1747143300 | phase=result | Time: 2026-05-12 10:55~2026-05-12 11:00 UTC | "
        "Order : DOWN | $10 | Result : UP"
    )
    rec = parse_log_line(line)
    assert rec is not None
    assert rec.won is False
    assert rec.order == "DOWN"


def test_compute_stats_win_rate():
    lines = [
        "slug_start_ts=1 | phase=result | Order : UP | $10 | Result : UP",
        "slug_start_ts=2 | phase=result | Order : UP | $10 | Result : DOWN",
    ]
    trades = [parse_log_line(line) for line in lines]
    trades = [t for t in trades if t]
    stats = compute_stats(trades)
    assert stats.wins == 1
    assert stats.losses == 1
    assert stats.win_rate == 50.0


def test_trades_to_table():
    line = "slug_start_ts=1 | phase=result | Order : UP | $10 | Result : UP"
    rec = parse_log_line(line)
    rows = trades_to_table([rec])
    assert rows[0]["Outcome"] == "Win"
    assert rows[0]["P&L"] == "—"


def test_polymarket_payout_uses_share_price():
    """A $1 buy at 62¢ wins $1.61 back, not another $1."""
    import bot

    quote = bot.polymarket_payout(1.0, 0.62)
    assert quote["shares"] == pytest.approx(1.0 / 0.62)
    assert quote["get_if_win"] == pytest.approx(1.0 / 0.62)
    assert quote["pnl_if_win"] == pytest.approx((1.0 / 0.62) - 1.0)
    assert quote["pnl_if_loss"] == pytest.approx(-1.0)

    filled = bot.polymarket_payout(0.0, 0.40, shares=2.5)
    assert filled["cost"] == pytest.approx(1.0)
    assert filled["get_if_win"] == pytest.approx(2.5)
    assert filled["pnl_if_win"] == pytest.approx(1.5)


def test_parse_log_line_exact_pnl():
    line = (
        "slug_start_ts=1747143300 | phase=result | Time: 2026-05-12 10:55~2026-05-12 11:00 UTC | "
        "Order : UP | $1 | Result : UP | Outcome : WIN | Rate : 0.6200 | Get : $1.61 | P&L : +0.61"
    )
    rec = parse_log_line(line)
    assert rec is not None
    assert rec.won is True
    assert rec.order_rate == pytest.approx(0.62)
    assert rec.get_usd == pytest.approx(1.61)
    assert rec.pnl_usd == pytest.approx(0.61)
    stats = compute_stats([rec])
    assert stats.priced_trades == 1
    assert stats.pnl_usd == pytest.approx(0.61)


def test_dashboard_pnl_from_rate():
    win = parse_log_line(
        "slug_start_ts=1 | phase=result | Order : UP | $1 | Result : UP | Outcome : WIN | Rate : 0.5000"
    )
    loss = parse_log_line(
        "slug_start_ts=2 | phase=result | Order : DOWN | $1 | Result : UP | Outcome : LOSS | Rate : 0.4000"
    )
    assert win is not None and loss is not None
    assert win.pnl_usd == pytest.approx(1.0)
    assert loss.pnl_usd == pytest.approx(-1.0)
    stats = compute_stats([win, loss])
    assert stats.priced_trades == 2
    assert stats.pnl_usd == pytest.approx(0.0)


def test_old_win_without_rate_is_not_counted_as_plus_stake():
    rec = parse_log_line(
        "slug_start_ts=1 | phase=result | Order : UP | $10 | Result : UP"
    )
    assert rec is not None
    assert rec.won is True
    assert rec.pnl_usd is None
    stats = compute_stats([rec])
    assert stats.wins == 1
    assert stats.priced_trades == 0
    assert stats.pnl_usd == 0.0


def test_pending_ignores_resolved_submit_rows():
    lines = [
        "slug_start_ts=10 | phase=submit | Order : DOWN | $1 | Result : pending",
        "slug_start_ts=10 | phase=result | Order : DOWN | $1 | Result : DOWN | Outcome : WIN | Rate : 0.5000 | P&L : +1.00",
        "slug_start_ts=30 | phase=submit | Order : UP | $1 | Result : pending",
    ]
    trades = [t for t in (parse_log_line(line) for line in lines) if t]
    stats = compute_stats(trades)
    assert stats.wins == 1
    assert stats.pending == 1


def test_fill_ignores_dummy_quantity():
    import bot

    strategy = bot.IntegratedBTCStrategy.__new__(bot.IntegratedBTCStrategy)
    quote = bot.polymarket_payout(1.0, 0.55)
    quote["intended_cost"] = 1.0
    strategy._refine_quote_from_fill(quote, 0.40, 5.0)
    assert quote["rate"] == pytest.approx(0.40)
    assert quote["cost"] == pytest.approx(1.0)
    assert quote["get_if_win"] == pytest.approx(2.5)


def test_martingale_base_from_market_buy(monkeypatch):
    monkeypatch.setattr("dotenv.load_dotenv", lambda *args, **kwargs: True)
    monkeypatch.delenv("MARTINGALE_BASE_USD", raising=False)
    monkeypatch.setenv("MARKET_BUY_USD", "10.0")
    import importlib
    import bot

    importlib.reload(bot)
    assert bot.MARTINGALE_BASE_USD == Decimal("10")
    assert bot.BOT_VERSION == "6.1.0"


def test_premium_plan_defaults(monkeypatch):
    monkeypatch.setattr("dotenv.load_dotenv", lambda *args, **kwargs: True)
    monkeypatch.setenv("BOT_PLAN", "premium")
    monkeypatch.delenv("PREDICTOR_MIN_SCORE", raising=False)
    monkeypatch.delenv("PREDICTOR_POLL_SECONDS", raising=False)
    monkeypatch.delenv("PREDICTOR_REQUIRE_TREND_ALIGN", raising=False)
    monkeypatch.delenv("PREDICTOR_REQUIRE_CANDLE_ALIGN", raising=False)
    import importlib
    import bot

    importlib.reload(bot)
    assert bot.IS_PREMIUM_PLAN is True
    assert bot.PREDICTOR_MIN_SCORE == 0.55
    assert bot.PREDICTOR_POLL_SECONDS == 3
    assert bot.PREDICTOR_REQUIRE_TREND_ALIGN is True


def test_trading_assets_env(monkeypatch):
    monkeypatch.setattr("dotenv.load_dotenv", lambda *args, **kwargs: True)
    monkeypatch.setenv("TRADING_ASSETS", "btc,eth,sol")
    monkeypatch.delenv("TRADING_ASSET", raising=False)
    import importlib
    import bot

    importlib.reload(bot)
    assert bot.ACTIVE_ASSETS == ["btc", "eth", "sol"]
    assert bot.MULTI_ASSET_MODE is True
    assert bot.make_trade_key("eth", 12345, True) == ("eth", 12345, 0)
    assert bot.make_trade_key("eth", 12345, False) == (12345, 0)


def test_legacy_slug_prefix_maps_asset(monkeypatch):
    monkeypatch.setattr("dotenv.load_dotenv", lambda *args, **kwargs: True)
    monkeypatch.delenv("TRADING_ASSETS", raising=False)
    monkeypatch.delenv("TRADING_ASSET", raising=False)
    monkeypatch.setenv("BTC_UPDOWN_SLUG_PREFIX", "eth-updown-5m")
    import importlib
    import bot

    importlib.reload(bot)
    assert bot.ACTIVE_ASSETS == ["eth"]
