from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal as D

import pandas as pd
import pytest

from app.services.outcomes import (
    FillLite,
    Leg,
    buy_outcome,
    forward_return,
    sell_outcome,
    skip_outcome,
)

START = date(2026, 1, 1)


def series(values: Sequence[float]) -> pd.Series:
    return pd.Series(values, index=[START + timedelta(days=i) for i in range(len(values))])


def fill(id: int, day: int, price: str, qty: str, fee: str = "0") -> FillLite:
    return FillLite(id, START + timedelta(days=day), D(price), D(qty), D(fee))


def test_closed_round_trip_with_fees():
    prices = series([100, 90, 80, 110, 120] + [130] * 25)
    spy = series([100, 101, 102, 103, 105] + [105] * 25)
    buy = fill(1, 0, "100", "10", fee="10")
    sell = fill(2, 4, "120", "10", fee="12")

    out = buy_outcome([buy], [Leg(buy, sell, D("10"))], prices, prices, spy)

    # 원가 1010, 회수 1188 → +17.62%
    assert out["status"] == "closed"
    assert out["realized_return"] == pytest.approx(0.1762, abs=1e-4)
    assert out["win"] is True
    assert out["holding_days"] == 4
    assert out["spy_return"] == pytest.approx(0.05)
    assert out["excess_return"] == pytest.approx(0.1262, abs=1e-4)
    assert out["max_drawdown"] == pytest.approx(-0.20)
    assert out["post_exit_20d"] == pytest.approx(130 / 120 - 1, abs=1e-4)


def test_partial_position_uses_mark_return():
    prices = series([100, 105, 110])
    b1, b2 = fill(1, 0, "100", "2"), fill(2, 1, "104", "2")
    sell = fill(3, 2, "110", "1")

    out = buy_outcome([b1, b2], [Leg(b1, sell, D("1"))], prices, prices, prices)

    assert out["status"] == "partial"
    assert out["avg_entry"] == pytest.approx(102)
    assert out["realized_return"] == pytest.approx(0.10)
    assert out["mark_return"] == pytest.approx(110 / 102 - 1, abs=1e-4)
    assert out["win"] is None
    assert out["closed_on"] is None


def test_forward_return_needs_enough_days():
    assert forward_return(series([100] * 10), START) is None


def test_sell_outcome_detects_selling_too_early():
    prices = series([100] * 5 + [150] * 30)
    buy, sell = fill(1, 0, "90", "1"), fill(2, 4, "100", "1")
    out = sell_outcome([sell], [Leg(buy, sell, D("1"))], prices)
    assert out["realized_return"] == pytest.approx(0.1111, abs=1e-4)
    assert out["post_exit_20d"] == pytest.approx(0.5)
    assert out["holding_days"] == 4
    assert out["post_exit_spy_20d"] is None  # SPY를 안 주면 비워 둔다


def test_sell_outcome_records_spy_for_adjusted_variant():
    prices = series([100] * 5 + [150] * 30)
    spy = series([100] * 5 + [110] * 30)
    buy, sell = fill(1, 0, "90", "1"), fill(2, 4, "100", "1")
    out = sell_outcome([sell], [Leg(buy, sell, D("1"))], prices, spy)
    # 판 뒤 20일: 종목 +50%, SPY +10% — 'SPY 조정' 변형은 이 둘의 차로 잘 판 매도를 다시 정의한다
    assert out["post_exit_spy_20d"] == pytest.approx(0.10)
    assert out["post_exit_20d"] == pytest.approx(0.5)  # 기존 기준은 그대로


def test_skip_outcome_tracks_forward_returns():
    prices = series([100] + [90] * 4 + [110] * 15 + [120] * 40 + [130] * 5)
    out = skip_outcome(prices, prices, START)
    assert out["status"] == "skipped"
    assert out["entry"] == 100
    assert out["fwd_5d"] == pytest.approx(0.10)  # 5거래일 뒤 = 6번째 값
    assert out["fwd_20d"] == pytest.approx(0.20)
    assert out["fwd_60d"] == pytest.approx(0.30)
    assert out["max_drawdown_20d"] == pytest.approx(-0.10)
    assert out["max_runup_20d"] == pytest.approx(0.20)
    assert out["tracking_done"] is True


def test_skip_outcome_still_tracking():
    prices = series([100, 95, 97])
    out = skip_outcome(prices, prices, START)
    assert out["fwd_5d"] is None and out["fwd_20d"] is None
    assert out["max_drawdown_20d"] == pytest.approx(-0.05)
    assert out["tracked_days"] == 2
    assert out["tracking_done"] is False
    # 오늘 보류해서 아직 다음 거래일이 없으면 모두 비어 있다
    today = skip_outcome(prices, prices, START + timedelta(days=2))
    assert today["max_drawdown_20d"] is None and today["tracked_days"] == 0


def test_sell_outcome_records_resolution_day():
    prices = series([100] * 25)
    buy, sell = fill(1, 0, "100", "10"), fill(2, 2, "100", "10")
    out = sell_outcome([sell], [Leg(buy, sell, D("10"))], prices)
    assert out["post_exit_on"] == (START + timedelta(days=22)).isoformat()
    early = sell_outcome([sell], [Leg(buy, sell, D("10"))], series([100] * 10))
    assert early["post_exit_on"] is None and early["post_exit_20d"] is None


# ---- 금액(달러) ----

# 금액 키를 넣기 전의 값. 기존 키는 하나도 달라지면 안 된다 (판정·성적표가 읽는다)
OLD_BUY_CLOSED = {
    "status": "closed",
    "opened_on": "2026-01-01",
    "closed_on": "2026-01-05",
    "holding_days": 4,
    "quantity": 10.0,
    "closed_quantity": 10.0,
    "avg_entry": 100.0,
    "realized_return": 0.1762,
    "mark_return": None,
    "spy_return": 0.05,
    "excess_return": 0.1262,
    "max_drawdown": -0.2,
    "post_exit_20d": 0.0833,
    "win": True,
}
OLD_BUY_PARTIAL = {
    "status": "partial",
    "opened_on": "2026-01-01",
    "closed_on": None,
    "holding_days": 2,
    "quantity": 4.0,
    "closed_quantity": 1.0,
    "avg_entry": 102.0,
    "realized_return": 0.1,
    "mark_return": 0.0784,
    "spy_return": 0.1,
    "excess_return": -0.0216,
    "max_drawdown": 0.0,
    "post_exit_20d": None,
    "win": None,
}
OLD_SELL = {
    "sold_on": "2026-01-05",
    "realized_return": 0.1111,
    "holding_days": 4,
    "post_exit_20d": 0.5,
    "post_exit_on": "2026-01-25",
    "post_exit_spy_20d": 0.1,
}
NEW_BUY_KEYS = {"invested", "closed_cost", "realized_pnl", "fees"}
NEW_SELL_KEYS = {"proceeds", "realized_pnl"}


def test_money_keys_are_additive_for_buys():
    prices = series([100, 90, 80, 110, 120] + [130] * 25)
    spy = series([100, 101, 102, 103, 105] + [105] * 25)
    buy, sell = fill(1, 0, "100", "10", fee="10"), fill(2, 4, "120", "10", fee="12")
    closed = buy_outcome([buy], [Leg(buy, sell, D("10"))], prices, prices, spy)
    assert {k: v for k, v in closed.items() if k not in NEW_BUY_KEYS} == OLD_BUY_CLOSED
    assert set(closed) == set(OLD_BUY_CLOSED) | NEW_BUY_KEYS

    rising = series([100, 105, 110])
    b1, b2 = fill(1, 0, "100", "2"), fill(2, 1, "104", "2")
    part = buy_outcome([b1, b2], [Leg(b1, fill(3, 2, "110", "1"), D("1"))], rising, rising, rising)
    assert {k: v for k, v in part.items() if k not in NEW_BUY_KEYS} == OLD_BUY_PARTIAL


def test_money_keys_are_additive_for_sells():
    prices = series([100] * 5 + [150] * 30)
    spy = series([100] * 5 + [110] * 30)
    buy, sell = fill(1, 0, "90", "1"), fill(2, 4, "100", "1")
    out = sell_outcome([sell], [Leg(buy, sell, D("1"))], prices, spy)
    assert {k: v for k, v in out.items() if k not in NEW_SELL_KEYS} == OLD_SELL
    assert set(out) == set(OLD_SELL) | NEW_SELL_KEYS


def test_buy_money_uses_fees_and_matches_realized_return():
    prices = series([100, 90, 80, 110, 120])
    buy, sell = fill(1, 0, "100", "10", fee="10"), fill(2, 4, "120", "10", fee="12")
    out = buy_outcome([buy], [Leg(buy, sell, D("10"))], prices, prices, prices)
    # 원가 1000 + 수수료 10, 회수 1200 - 수수료 12
    assert out["invested"] == 1010.0
    assert out["closed_cost"] == 1010.0
    assert out["realized_pnl"] == 178.0
    assert out["fees"] == 22.0  # 그 손익에 들어간 수수료: 매수 10 + 매도 12
    # 수익률과 같은 조각·같은 수수료 배분으로 계산한 값이다
    ratio = out["realized_pnl"] / out["closed_cost"]
    assert ratio == pytest.approx(out["realized_return"], abs=1e-4)


def test_buy_money_for_open_and_partial_positions():
    prices = series([100, 105, 110])
    b1, b2 = fill(1, 0, "100", "2", fee="1"), fill(2, 1, "104", "2", fee="1")
    still = buy_outcome([b1, b2], [], prices, prices, prices)
    assert still["invested"] == 410.0  # 200 + 208 + 수수료 2
    assert still["closed_cost"] is None and still["realized_pnl"] is None
    assert still["fees"] is None  # 아직 판 게 없으면 손익도, 거기 들어간 수수료도 없다

    sell = fill(3, 2, "110", "1")
    part = buy_outcome([b1, b2], [Leg(b1, sell, D("1"))], prices, prices, prices)
    # 판 1주의 원가만: 100 + 수수료 1의 절반
    assert part["invested"] == 410.0
    assert part["closed_cost"] == 100.5
    assert part["realized_pnl"] == 9.5
    assert part["fees"] == 0.5  # 판 1주 몫만 (매도 체결에는 수수료가 없다)


def test_sell_money_counts_matched_legs_only():
    prices = series([100] * 30)
    b1, b2 = fill(1, 0, "90", "1"), fill(2, 1, "120", "2")
    sell = fill(3, 4, "100", "3", fee="3")
    out = sell_outcome([sell], [Leg(b1, sell, D("1")), Leg(b2, sell, D("2"))], prices)
    assert out["proceeds"] == 297.0  # 300 - 수수료 3
    assert out["realized_pnl"] == -33.0  # 원가 90 + 240
    # 매수 기록 없이 판 매도는 원가를 모른다
    orphan = sell_outcome([sell], [], prices)
    assert orphan["proceeds"] is None and orphan["realized_pnl"] is None


def test_buy_fees_are_zero_when_the_fills_carry_none():
    """수수료가 응답에 없는 증권사 가져오기(fee=0): 손익이 수수료 전 금액임을 알 수 있어야 한다."""
    prices = series([100, 90, 80, 110, 120])
    buy, sell = fill(1, 0, "100", "10"), fill(2, 4, "120", "10")
    out = buy_outcome([buy], [Leg(buy, sell, D("10"))], prices, prices, prices)
    assert out["fees"] == 0.0 and out["realized_pnl"] == 200.0
    # 매도 쪽에만 수수료가 있어도 센다 (수량 비율로 나눈 몫)
    half = fill(3, 4, "120", "20", fee="3")
    out = buy_outcome([buy], [Leg(buy, half, D("10"))], prices, prices, prices)
    assert out["fees"] == 1.5 and out["realized_pnl"] == 198.5
