import random
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from app.services.engine.case import Case
from app.services.habits import (
    ADD_DOWN,
    ADD_UP,
    HOLD_BUCKETS,
    LARGE,
    MID,
    NEW,
    SMALL,
    EntryState,
    by_hold,
    by_size,
    entry_kind,
    first_buy,
    hold_bucket,
    hold_profile,
    hold_record,
    prior_return,
    walk_entries,
)
from app.services.importer.fifo import FillIn, match_fifo
from app.services.position import PricedFill

DAY0 = date(2026, 1, 1)


def f(id: int, side: str, day: int, price: str, qty: str, seq: int = 0) -> PricedFill:
    return PricedFill(id, side, DAY0 + timedelta(days=day), seq, D(price), D(qty))


# ---- 진입 방식 ----


def test_first_buy_is_new_and_adds_see_prior_average():
    walk = walk_entries(
        [f(1, "buy", 0, "100", "10"), f(2, "buy", 1, "80", "10"), f(3, "buy", 2, "95", "5")]
    )
    assert walk.states[1] == EntryState(D(0), None)
    assert walk.states[2] == EntryState(D(10), D(100))
    assert walk.states[3] == EntryState(D(20), D(90))  # (100×10 + 80×10) / 20
    assert entry_kind(walk.states[1], D("100")) == NEW
    assert entry_kind(walk.states[2], D("80")) == ADD_DOWN
    assert entry_kind(walk.states[3], D("95")) == ADD_UP
    assert prior_return(walk.states[1], D("100")) is None
    assert prior_return(walk.states[2], D("80")) == -0.2
    assert prior_return(walk.states[3], D("95")) == pytest.approx(0.0556)


def test_same_price_as_average_is_not_averaging_down():
    assert entry_kind(EntryState(D(5), D("50")), D("50")) == ADD_UP


def test_sells_consume_oldest_lots_first():
    walk = walk_entries(
        [
            f(1, "buy", 0, "100", "10"),
            f(2, "buy", 1, "60", "10"),
            f(3, "sell", 2, "70", "15"),  # 100달러 lot 전부 + 60달러 lot 절반
            f(4, "buy", 3, "65", "5"),
        ]
    )
    # 남은 건 60달러 lot 5주뿐이라 65달러 매수는 불타기
    assert walk.states[4] == EntryState(D(5), D(60))
    assert entry_kind(walk.states[4], D("65")) == ADD_UP
    assert walk.open_qty == {1: D(0), 2: D(5), 4: D(5)}


def test_buy_after_full_exit_is_new_again():
    walk = walk_entries(
        [f(1, "buy", 0, "100", "3"), f(2, "sell", 5, "90", "3"), f(3, "buy", 9, "50", "3")]
    )
    assert walk.states[3] == EntryState(D(0), None)


def test_same_day_order_follows_seq_then_id():
    # 같은 날 판 뒤 다시 산 것: seq가 순서를 정한다 (입력 순서와 무관)
    fills = [
        f(3, "buy", 4, "40", "2", seq=1),
        f(2, "sell", 4, "45", "2", seq=0),
        f(1, "buy", 0, "50", "2"),
    ]
    assert walk_entries(fills).states[3] == EntryState(D(0), None)
    # seq가 같으면 id 순: 5가 6보다 먼저
    walk = walk_entries([f(6, "buy", 0, "10", "1"), f(5, "buy", 0, "20", "1")])
    assert walk.states[5].prior_qty == 0 and walk.states[6] == EntryState(D(1), D(20))


def test_sell_without_prior_buy_is_ignored():
    walk = walk_entries([f(1, "sell", 0, "100", "5"), f(2, "buy", 1, "90", "5")])
    assert walk.states[2] == EntryState(D(0), None)
    assert walk.open_qty == {2: D(5)}


@pytest.mark.parametrize("seed", range(30))
def test_walk_leaves_the_same_open_lots_as_match_fifo(seed: int):
    """lot 소진이 match_fifo와 한 치도 다르지 않아야 평단이 FIFO 손익과 맞는다."""
    rng = random.Random(seed)
    fills, held = [], D(0)
    for i in range(1, 60):
        # 가끔은 들고 있는 것보다 많이 팔고(짝 없는 매도), 가끔은 첫 체결이 매도다
        side = "buy" if rng.random() < 0.55 else "sell"
        qty = D(rng.randint(1, 40)) / 4
        if side == "sell" and rng.random() < 0.3:
            qty = held / 2 if held > 0 else qty  # 일부 매도
        held = held + qty if side == "buy" else max(held - qty, D(0))
        price = str(rng.randint(5, 200))
        fills.append(f(i, side, rng.randint(0, 20), price, str(qty), seq=rng.randint(0, 2)))
    rng.shuffle(fills)

    walk = walk_entries(fills)
    fifo = match_fifo(FillIn(x.id, x.side, x.trade_date, x.seq, x.quantity) for x in fills)

    assert walk.open_qty == fifo.open_qty
    assert set(walk.states) == {x.id for x in fills if x.side == "buy"}
    # 매수 직전 수량 = 그 체결을 빼고 그 시점까지만 짝지었을 때 남은 수량
    order = sorted(fills, key=lambda x: (x.trade_date, x.seq, x.id))
    for n, x in enumerate(order):
        if x.side == "buy":
            before = match_fifo(
                FillIn(y.id, y.side, y.trade_date, y.seq, y.quantity) for y in order[:n]
            )
            assert walk.states[x.id].prior_qty == sum(before.open_qty.values(), D(0))


def test_first_buy_of_a_decision():
    fills = [f(9, "buy", 3, "10", "1"), f(4, "buy", 3, "11", "1", seq=1), f(7, "buy", 2, "12", "1")]
    first = first_buy(fills)
    assert first is not None and first.id == 7
    assert first_buy([f(1, "sell", 0, "10", "1")]) is None


# ---- 보유 기간 ----


def closed(id: int, held: int | None, ret: float = 0.1, invested: float | None = None) -> Case:
    return Case(
        id=id,
        ticker="IONQ",
        decided_on=DAY0,
        closed_on=DAY0 + timedelta(days=held or 0),
        win=ret > 0,
        ret=ret,
        holding_days=held,
        invested=invested,
    )


def test_hold_bucket_edges():
    keys = {days: hold_bucket(days).key for days in (0, 1, 3, 4, 10, 11, 30, 31, 400)}
    assert keys == {
        0: "d0",
        1: "d1_3",
        3: "d1_3",
        4: "d4_10",
        10: "d4_10",
        11: "d11_30",
        30: "d11_30",
        31: "d31",
        400: "d31",
    }
    assert [b.label for b in HOLD_BUCKETS] == ["당일", "1~3일", "4~10일", "11~30일", "31일 넘게"]


def test_by_hold_keeps_fixed_order_and_skips_unknown_days():
    groups = by_hold([closed(1, 45), closed(2, 0), closed(3, 2), closed(4, None)])
    assert list(groups) == [b.key for b in HOLD_BUCKETS]  # 짧은 것부터, 빈 구간 포함
    assert {k: [c.id for c in v] for k, v in groups.items() if v} == {
        "d0": [2],
        "d1_3": [3],
        "d31": [1],
    }


def test_hold_profile_and_lookup():
    cases = [closed(1, 40, -0.3), closed(2, 90, -0.5), closed(3, 35, 0.2), closed(4, 2, 0.05)]
    profile = hold_profile(cases)
    assert (profile["d31"].n, profile["d31"].wins) == (3, 1)
    assert profile["d31"].median_return == -0.3
    assert profile["d4_10"].n == 0 and profile["d4_10"].win_rate is None
    # 보유일로 찾기: 41일째면 '31일 넘게' 구간
    bucket = hold_bucket(41)
    assert (bucket.label, bucket.phrase) == ("31일 넘게", "31일 넘게 든")
    assert profile[bucket.key].wins == 1
    assert profile[hold_bucket(1).key].n == 1


def test_hold_record_gives_the_label_and_stats_for_held_days():
    cases = [closed(1, 40, -0.3), closed(2, 90, -0.5), closed(3, 35, 0.2), closed(4, 2, 0.05)]
    label, record = hold_record(cases, 41)
    assert label == "31일 넘게"
    assert (record.n, record.wins, record.median_return) == (3, 1, -0.3)
    assert record == hold_profile(cases)["d31"]
    label, record = hold_record(cases, 3)
    assert (label, record.n, record.wins) == ("1~3일", 1, 1)
    # 그 구간에서 끝난 매매가 없어도 구간 이름은 알려 준다
    label, record = hold_record(cases, 7)
    assert (label, record.n, record.win_rate) == ("4~10일", 0, None)


# ---- 매수 금액 ----


def test_by_size_splits_into_quartiles():
    cases = [closed(i, 5, invested=100.0 * i) for i in range(1, 9)]  # 100 ~ 800
    groups = by_size(cases)
    assert [c.id for c in groups[SMALL]] == [1, 2]
    assert [c.id for c in groups[MID]] == [3, 4, 5, 6]
    assert [c.id for c in groups[LARGE]] == [7, 8]


def test_by_size_needs_eight_amounts():
    seven = [closed(i, 5, invested=100.0 * i) for i in range(1, 8)]
    assert by_size(seven) == {}
    # 금액 없는 매매(재계산 전 데이터)는 세지 않는다
    assert by_size([*seven, closed(8, 5), closed(9, 5)]) == {}
    assert by_size([*seven, closed(8, 5), closed(9, 5, invested=50.0)]) != {}


def test_by_size_gives_up_when_amounts_do_not_spread():
    assert by_size([closed(i, 5, invested=500.0) for i in range(1, 10)]) == {}


def test_by_size_keeps_ties_together():
    amounts = [100.0, 100.0, 100.0, 200.0, 300.0, 400.0, 900.0, 900.0, 900.0]
    groups = by_size([closed(i, 5, invested=a) for i, a in enumerate(amounts, 1)])
    assert [c.invested for c in groups[SMALL]] == [100.0] * 3
    assert [c.invested for c in groups[LARGE]] == [900.0] * 3
