from dataclasses import replace
from datetime import date, timedelta

import pytest

from app.services.engine.case import Case
from app.services.outcomes import plan_status
from app.services.report import SellCase, SkipCase, build_report, find_mistakes, holding

TODAY = date(2026, 10, 21)
SURGE = {"ret_5d": 0.30, "rsi14": 82}


def case(
    id: int,
    ret: float | None,
    tags: set[str] = frozenset(),  # type: ignore[assignment]
    emotion: str | None = None,
    ctx: dict | None = None,
    held: int = 10,
    post: float | None = None,
    plan: str | None = None,
    ticker: str = "IONQ",
    followed: bool | None = None,
) -> Case:
    opened = TODAY - timedelta(days=200 - id)
    closed = ret is not None
    return Case(
        id=id,
        ticker=ticker,
        decided_on=opened,
        tags=frozenset(tags),
        emotion=emotion,
        context=ctx or {},
        closed_on=opened + timedelta(days=held) if closed else None,
        win=ret > 0 if ret is not None else None,
        ret=ret,
        post_exit_20d=post,
        holding_days=held if closed else None,
        plan=plan,
        followed=followed,
    )


def test_empty_history():
    r = build_report([])
    assert r.overall.n == 0
    assert r.mistakes == []
    assert r.early_exits.rate is None


def test_overall_excludes_open_positions():
    r = build_report([case(1, 0.1), case(2, -0.2), case(3, None)])
    assert r.overall.n == 2
    assert r.overall.wins == 1
    assert r.open_count == 1


def test_groups_by_tag_and_emotion_worst_first():
    buys = [
        *(case(i, -0.1, {"momentum_chase"}, emotion="fomo") for i in range(1, 4)),
        case(4, 0.2, {"momentum_chase"}, emotion="fomo"),
        *(case(i, 0.1, {"earnings"}, emotion="calm") for i in range(5, 9)),
    ]
    r = build_report(buys)
    assert [p.key for p in r.by_tag] == ["momentum_chase", "earnings"]
    assert r.by_tag[0].stats.wins == 1 and r.by_tag[0].stats.n == 4
    assert [p.key for p in r.by_emotion] == ["fomo", "calm"]
    assert r.tagged == 8


def test_small_samples_sorted_after_enough():
    buys = [case(1, -0.1, {"theme"}), *(case(i, 0.1, {"earnings"}) for i in range(2, 5))]
    r = build_report(buys)
    # theme은 승률 0%지만 1건뿐이라 뒤로
    assert [p.key for p in r.by_tag] == ["earnings", "theme"]


def test_mistakes_need_samples_and_losses():
    buys = [
        *(case(i, -0.1, {"momentum_chase"}, ctx=SURGE) for i in range(1, 5)),
        case(5, -0.3, {"community_tip"}),  # 1건뿐 → 실수 후보 아님
        *(case(i, 0.1, {"earnings"}) for i in range(6, 10)),
    ]
    r = build_report(buys)
    keys = {(p.kind, p.key) for p in r.mistakes}
    assert ("tag", "momentum_chase") in keys
    assert ("situation", "surge_5d") in keys
    assert all(p.key != "community_tip" for p in r.mistakes)
    assert all(p.key != "earnings" for p in r.mistakes)
    assert len(r.mistakes) <= 3


def test_mistakes_ignore_kept_plan_even_if_losing():
    kept = build_report([case(i, -0.05, plan="kept") for i in range(1, 5)]).by_plan
    assert find_mistakes(kept) == []
    broken = build_report([case(i, -0.2, plan="broken") for i in range(1, 5)]).by_plan
    assert [p.key for p in find_mistakes(broken)] == ["broken"]
    assert broken[0].sentence.startswith("계획을 어긴 매매 4건 중 0건 수익")


def test_early_exits():
    buys = [case(1, 0.1, post=0.25), case(2, 0.05, post=0.08), case(3, -0.1, post=-0.1)]
    buys += [case(4, 0.1, post=0.01), case(5, 0.1)]  # 5: 아직 20거래일 안 지남
    e = build_report(buys).early_exits
    assert e.n == 4
    assert e.early == 2
    assert e.good == 1
    assert e.rate == pytest.approx(0.5)
    assert [c.id for c in e.worst] == [1, 2]


def test_holding_losers_longer():
    cases = [case(i, 0.1, held=5) for i in range(1, 4)] + [
        case(i, -0.1, held=40) for i in range(4, 7)
    ]
    h = holding(cases)
    assert (h.win_days, h.loss_days) == (5, 40)
    assert h.holds_losers
    assert not holding(cases[:2] + cases[3:]).holds_losers  # 수익 2건이면 판단 보류


def test_sell_groups_rebound():
    sells = [
        SellCase(i, "IONQ", TODAY, frozenset({"fear"}), -0.05, post)
        for i, post in enumerate([0.2, 0.1, -0.08, None])
    ]
    g = build_report([], sells).sells
    assert len(g) == 1
    assert (g[0].key, g[0].n, g[0].rebounds, g[0].drops) == ("fear", 3, 2, 1)


def test_ticker_groups_need_two_trades():
    buys = [case(1, 0.1, ticker="AAPL"), case(2, -0.1), case(3, -0.2)]
    assert [p.key for p in build_report(buys).by_ticker] == ["IONQ"]


# ---- 계획 준수 ----

CLOSED = {"status": "closed", "avg_entry": 100.0, "max_drawdown": -0.08, "holding_days": 20}


def test_plan_status_none_without_plan_or_before_close():
    assert plan_status(CLOSED, None, None) == "none"
    assert plan_status({**CLOSED, "status": "open"}, 90.0, 30) is None


def test_plan_status_stop():
    assert plan_status(CLOSED, 90.0, None) == "kept"  # 최저 -8%, 손절 -10%
    assert plan_status(CLOSED, 94.0, None) == "kept"  # 손절 -6%, 3% 여유 안
    assert plan_status(CLOSED, 97.0, None) == "broken"  # 손절 -3%인데 -8%까지 버팀
    assert plan_status({**CLOSED, "max_drawdown": None}, 90.0, None) is None


def test_plan_status_horizon():
    assert plan_status(CLOSED, None, 10) == "kept"  # 20일 = 계획의 2배까지는 허용
    assert plan_status(CLOSED, None, 9) == "broken"
    assert plan_status(CLOSED, 90.0, 5) == "broken"


# ---- 보류 ----


def skip(id: int, fwd: float | None, verdict: str = "against") -> SkipCase:
    return SkipCase(id, "IONQ", TODAY - timedelta(days=100 - id), verdict, fwd, None)


def test_skip_groups_by_verdict():
    skips = [skip(1, -0.1), skip(2, -0.02), skip(3, 0.12), skip(4, 0.03, "caution"), skip(5, None)]
    r = build_report([], skips=skips)
    assert (r.skips.n, r.skips.good, r.skips.missed, r.skips.tracking) == (4, 2, 1, 1)
    assert [g.key for g in r.skips_by_verdict] == ["caution", "against"]  # VERDICTS 순
    against = r.skips_by_verdict[1]
    assert (against.n, against.good, against.tracking) == (3, 2, 1)
    assert against.good_rate == pytest.approx(2 / 3)
    assert [s.id for s in r.recent_skips] == [5, 4, 3, 2, 1]


def test_overriding_verdict_is_a_mistake_but_following_is_not():
    overrode = [case(i, -0.2, followed=False) for i in range(1, 5)]
    followed = [case(i, -0.2, followed=True) for i in range(5, 9)]
    unknown = [case(9, 0.1)]
    r = build_report([*overrode, *followed, *unknown])
    assert [(p.key, p.stats.n) for p in r.by_follow] == [("followed", 4), ("overrode", 4)]
    keys = [p.key for p in r.mistakes]
    assert "overrode" in keys and "followed" not in keys
    by_key = {p.key: p for p in r.mistakes}
    assert by_key["overrode"].sentence.startswith("판정을 거스른 매매 4건 중 0건 수익")


def test_case_from_decision_sets_followed():
    from app.models import Decision
    from app.services.engine.case import case_from_decision

    def d(verdict, action, side="buy"):
        return Decision(
            id=1, ticker="A", side=side, source="consult", decided_on=TODAY, reason_tags=[],
            verdict=verdict, user_action=action,
        )  # fmt: skip

    assert case_from_decision(d("against", "executed")).followed is False
    assert case_from_decision(d("recommend", "executed")).followed is True
    assert case_from_decision(d("recommend", "skipped", side="sell")).followed is False
    assert case_from_decision(d("caution", "executed")).followed is None
    assert case_from_decision(d("against", "pending")).followed is None


def test_case_from_decision_divides_stop_by_split_factor():
    from decimal import Decimal

    from app.models import Decision
    from app.services.engine.case import case_from_decision

    # 손절가 $80으로 샀고 그 뒤 2:1 분할 → 보정 후 매수가 50, 손절 40.
    # 최저점 -20%(=40)는 손절을 깬 게 아니다
    closed = {
        "status": "closed",
        "avg_entry": 50.0,
        "max_drawdown": -0.2,
        "holding_days": 5,
        "closed_on": "2026-03-01",
        "win": True,
        "realized_return": 0.1,
        "plan_factor": 2.0,
    }
    d = Decision(
        id=1,
        ticker="A",
        side="buy",
        source="consult",
        decided_on=date(2026, 2, 1),
        reason_tags=[],
        stop_price=Decimal("80"),
        outcome=closed,
        user_action="executed",
    )
    assert case_from_decision(d).plan == "kept"
    d.outcome = {
        **closed,
        "plan_factor": 1.0,
    }  # 보정 없이 80과 비교하면 항상 '어김'으로 잘못 나온다
    assert case_from_decision(d).plan == "broken"


def test_by_mode_splits_beast_from_normal():
    cases = [
        case(1, 0.1, ctx={"mode": "beast"}),
        case(2, -0.05, ctx={"mode": "beast"}),
        case(3, 0.2),
        case(4, -0.1),
    ]
    r = build_report(cases)
    assert {p.key: p.stats.n for p in r.by_mode} == {"beast": 2, "normal": 2}


def test_by_mode_hidden_without_beast_trades():
    r = build_report([case(1, 0.1), case(2, -0.1)])
    assert r.by_mode == []


def test_mode_group_can_be_listed_as_a_mistake():
    r = build_report([case(i, -0.1, ctx={"mode": "beast"}) for i in range(1, 5)])
    by_kind = {p.kind: p for p in r.mistakes}
    assert by_kind["mode"].sentence.startswith("야수의 심장 (1~2일 단타) 매매 4건 중 0건 수익")


# ---- 돈으로 본 성적 ----


def paid(
    id: int,
    pnl: float,
    invested: float = 1000.0,
    held: int = 10,
    entry: str | None = "new",
    ticker: str = "IONQ",
    fees: float | None = None,
) -> Case:
    """금액이 기록된 청산 매수. 수익률은 손익 ÷ 매수 금액."""
    c = case(id, pnl / invested, held=held, ticker=ticker)
    return replace(c, pnl=pnl, invested=invested, entry_kind=entry, fees=fees)


def test_money_is_hidden_until_amounts_exist():
    r = build_report([case(1, 0.1), case(2, -0.2)])  # 재계산 전 데이터: 금액 키 없음
    assert r.money is None
    assert [g.pnl for g in r.by_hold] == [None]  # 묶음은 만들어지지만 금액은 비어 있다
    assert r.by_entry == [] and r.by_size == []


def test_money_summary_many_small_wins_one_big_loss():
    buys = [
        paid(1, 100.0),
        paid(2, 50.0),
        paid(3, 150.0),
        paid(4, -600.0),
        paid(5, -300.0),
        paid(6, -300.0),
        case(7, 0.5),  # 금액 없는 매매는 빼고 센다
        replace(case(8, None), invested=500.0),  # 보유 중
    ]
    m = build_report(buys).money
    assert m is not None
    assert (m.n, m.winners, m.losers) == (6, 3, 3)
    assert (m.gains, m.losses, m.total) == (300.0, -1200.0, -900.0)
    assert m.avg_gain == pytest.approx(100.0) and m.avg_loss == pytest.approx(-400.0)
    assert m.payoff == pytest.approx(0.25)
    # 손익비 0.25면 80%를 이겨야 본전인데 실제로는 50%
    assert m.breakeven_win_rate == pytest.approx(0.8)
    assert m.win_rate == pytest.approx(0.5)
    assert m.worst_share == pytest.approx(0.5)  # 잃은 1200 중 600이 한 건
    assert [c.id for c in m.worst] == [4, 5, 6]
    assert [c.id for c in m.best] == [3, 1, 2]


def test_money_lists_stop_at_five_each():
    buys = [paid(i, -10.0 * i) for i in range(1, 8)] + [paid(i, 10.0 * i) for i in range(8, 15)]
    m = build_report(buys).money
    assert m is not None
    assert [c.id for c in m.worst] == [7, 6, 5, 4, 3]
    assert [c.id for c in m.best] == [14, 13, 12, 11, 10]


def test_money_without_losses_or_without_gains():
    only_wins = build_report([paid(1, 10.0), paid(2, 20.0)]).money
    assert only_wins is not None
    assert only_wins.avg_loss is None and only_wins.payoff is None
    assert only_wins.breakeven_win_rate is None and only_wins.worst_share is None
    assert only_wins.worst == []
    only_losses = build_report([paid(1, -10.0), paid(2, -30.0)]).money
    assert only_losses is not None
    assert only_losses.payoff is None and only_losses.best == []
    assert only_losses.worst_share is None  # 손실 2건에서 '한 건이 75%'는 뻔한 말이다
    three = build_report([paid(1, -10.0), paid(2, -30.0), paid(3, -60.0)]).money
    assert three is not None and three.worst_share == pytest.approx(0.6)


def test_breakeven_win_rate_needs_samples_on_both_sides():
    """수익 1건·손실 1건으로 '본전 승률 60%'라고 단정하지 않는다 (표의 '표본 적음'과 같은 기준)."""
    two = build_report([paid(1, 20.0), paid(2, -30.0)]).money
    assert two is not None
    assert two.payoff == pytest.approx(20 / 30)  # 손익비 자체는 건수와 함께 보여 준다
    assert two.breakeven_win_rate is None
    lopsided = build_report([*(paid(i, 20.0) for i in range(1, 6)), paid(6, -30.0)]).money
    assert lopsided is not None and lopsided.breakeven_win_rate is None  # 손실이 1건뿐
    enough = build_report(
        [*(paid(i, 20.0) for i in range(1, 4)), *(paid(i, -30.0) for i in range(4, 7))]
    ).money
    assert enough is not None and enough.breakeven_win_rate == pytest.approx(0.6)


def test_money_counts_trades_without_recorded_fees():
    """수수료가 0으로 저장된 매매(증권사 응답에 수수료가 없음)는 손익이 수수료 전 금액이다."""
    none_recorded = build_report([paid(1, 10.0, fees=0.0), paid(2, -5.0, fees=0.0)]).money
    assert none_recorded is not None and none_recorded.fee_free == 2 == none_recorded.n
    mixed = build_report([paid(1, 10.0, fees=0.0), paid(2, -5.0, fees=1.2)]).money
    assert mixed is not None and mixed.fee_free == 1
    all_paid = build_report([paid(1, 10.0, fees=0.4), paid(2, -5.0, fees=1.2)]).money
    assert all_paid is not None and all_paid.fee_free == 0
    # 수수료 키가 없는 결과가 섞이면 어느 쪽인지 말할 수 없다
    unknown = build_report([paid(1, 10.0, fees=0.0), paid(2, -5.0)]).money
    assert unknown is not None and unknown.fee_free is None


def test_hold_groups_run_short_to_long_with_dollar_totals():
    buys = [
        *(paid(i, 20.0, held=2) for i in range(1, 4)),
        *(paid(i, -300.0, held=60) for i in range(4, 7)),
        paid(7, 10.0, held=0),
    ]
    r = build_report(buys)
    assert [(g.label, g.stats.n, g.stats.wins, g.pnl) for g in r.by_hold] == [
        ("당일", 1, 1, 10.0),
        ("1~3일", 3, 3, 60.0),
        ("31일 넘게", 3, 0, -900.0),
    ]
    assert r.money is not None and sum(g.pnl or 0 for g in r.by_hold) == r.money.total


def test_entry_groups_keep_fixed_order_and_skip_unknown():
    buys = [
        paid(1, -50.0, entry="add_up"),
        paid(2, -200.0, entry="add_down"),
        paid(3, -100.0, entry="add_down"),
        paid(4, 30.0, entry="new"),
        paid(5, 30.0, entry=None),  # 진입 방식이 아직 계산 안 된 매매
    ]
    r = build_report(buys)
    assert [(g.key, g.label, g.stats.n, g.pnl) for g in r.by_entry] == [
        ("new", "새로 진입", 1, 30.0),
        ("add_down", "물타기", 2, -300.0),
        ("add_up", "불타기", 1, -50.0),
    ]


def test_size_groups_need_eight_amounts():
    small = [paid(i, 5.0, invested=100.0 * i) for i in range(1, 8)]
    assert build_report(small).by_size == []
    r = build_report([*small, paid(8, -400.0, invested=5000.0)])
    assert [(g.key, g.stats.n, g.pnl) for g in r.by_size] == [
        ("small", 2, 10.0),
        ("mid", 4, 20.0),
        ("large", 2, -395.0),
    ]
    assert r.by_size[0].label == "작게 (하위 25%)"


def test_long_holds_and_averaging_down_become_mistakes():
    buys = [
        *(paid(i, -300.0, held=60, entry="add_down") for i in range(1, 5)),
        *(paid(i, 20.0, held=2, entry="new", ticker=f"T{i}") for i in range(5, 12)),
    ]
    r = build_report(buys)
    by_kind = {p.kind: p for p in r.mistakes}
    assert by_kind["hold"].key == "d31" and by_kind["entry"].key == "add_down"
    assert by_kind["hold"].sentence == (
        "31일 넘게 든 매매 4건 중 0건 수익, 중앙값 -30.0% (평균 -30.0%)"
    )
    assert by_kind["entry"].sentence.startswith("물타기로 산 매매 4건 중 0건 수익")
    # 잘된 묶음(1~3일·새로 진입)은 후보가 아니다
    assert {p.key for p in r.mistakes} == {"d31", "add_down", "IONQ"}


def test_a_first_purchase_is_not_listed_as_a_mistake():
    """'새로 진입'은 모든 포지션의 시작이지 습관이 아니다. 표에는 나오지만 실수 후보는 아니다."""
    buys = [
        *(paid(i, -50.0, held=2, entry="new", ticker=f"N{i}") for i in range(1, 9)),
        *(paid(i, 40.0, held=20, entry="add_up", ticker=f"U{i}") for i in range(9, 13)),
    ]
    r = build_report(buys)
    assert [(g.key, g.stats.n, g.stats.wins) for g in r.by_entry] == [
        ("new", 8, 0),
        ("add_up", 4, 4),
    ]
    assert [(p.kind, p.key) for p in r.mistakes] == [("hold", "d1_3")]


def test_a_group_holding_every_trade_is_not_a_habit():
    """매매가 전부 한 구간이면 그 줄은 전체 성적을 다시 말할 뿐이다 (반복되는 실수에 안 올린다)."""
    buys = [
        paid(i, 30.0 if i <= 4 else -30.0, held=2, entry="add_down", ticker=f"T{i}")
        for i in range(1, 13)
    ]
    r = build_report(buys)
    assert r.overall.n == 12 and r.overall.wins == 4
    assert [(g.key, g.stats.n) for g in r.by_hold] == [("d1_3", 12)]
    assert [(g.key, g.stats.n) for g in r.by_entry] == [("add_down", 12)]
    assert r.mistakes == []
    # 다른 구간이 하나라도 있으면 비교가 되므로 다시 후보가 된다
    r = build_report([*buys, paid(13, 30.0, held=45, entry="new", ticker="T13")])
    assert {(p.kind, p.key) for p in r.mistakes} == {("hold", "d1_3"), ("entry", "add_down")}


def test_case_from_decision_reads_money_keys():
    from app.models import Decision
    from app.services.engine.case import case_from_decision

    outcome = {
        "status": "closed",
        "closed_on": "2026-03-01",
        "win": False,
        "realized_return": -0.1,
        "holding_days": 28,
        "invested": 1000.0,
        "closed_cost": 1000.0,
        "realized_pnl": -100.0,
        "entry_kind": "add_down",
        "fees": 2.5,
    }
    d = Decision(
        id=1, ticker="A", side="buy", source="csv", decided_on=date(2026, 2, 1),
        reason_tags=[], outcome=outcome,
    )  # fmt: skip
    c = case_from_decision(d)
    assert (c.pnl, c.invested, c.entry_kind, c.fees) == (-100.0, 1000.0, "add_down", 2.5)
    # 일부만 판 매수: 손익은 청산된 뒤에만, 매수 금액은 바로 안다
    d.outcome = {**outcome, "status": "partial", "win": None}
    part = case_from_decision(d)
    assert (part.pnl, part.invested, part.fees) == (None, 1000.0, None)
    # 금액 키가 없는 예전 결과도 그대로 읽힌다
    d.outcome = {"status": "closed", "closed_on": "2026-03-01", "win": True}
    old = case_from_decision(d)
    assert (old.pnl, old.invested, old.entry_kind, old.fees) == (None, None, None, None)
