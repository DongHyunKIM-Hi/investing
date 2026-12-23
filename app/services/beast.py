"""야수의 심장: 하이리스크 1~2거래일 단타 전용 상담 모드 (순수 함수).

종목은 사용자가 가져온다 — 앱은 종목을 추천하지 않는다 (ROADMAP '하지 않을 것').
이 모드가 강제하는 것은 두 가지뿐이다:
- 계획 필수: 목표가·손절가·기간(1~2거래일) 없이는 판정하지 않는다
- 단타는 단타끼리: 유사 전적·패턴 비교에서 일반 매매와 섞지 않는다 (보유 기간이 다르면 통계 오염)

단타 전적 = 단타 모드로 상담한 매매 + **3일 안에 청산된 매수**(`is_short_hold`).
가져온 실제 매매에는 모드 표시가 없어서, 표시만 보면 첫 단타 상담은 늘 '데이터 부족'이 된다.
실제로 짧게 끝낸 매매가 곧 내 단타 전적이다. 다만 '길게 보려다 금방 판' 매매도 섞인다
(의도가 아니라 결과로 고른 것, docs/EVALUATION.md §6 개정 5).
보유 중인 단타가 계획 기간을 넘기면 `overstay_days`로 알린다
(단타가 장투로 바뀌는 것이 큰 손실의 시작).

모드는 Decision.context["mode"] = "beast"로 저장한다 (마이그레이션 불필요, Case.context로 전달).
알려진 한계: 시세가 일봉뿐이라 장중 손절가 터치는 못 본다 — 계획 준수 판정은 종가 기준 근사.
"""

from collections.abc import Iterable, Mapping
from datetime import date, timedelta
from typing import Any

from app.services.engine.case import Case

MODE_KEY = "mode"
BEAST = "beast"
MAX_HORIZON_DAYS = 2
SHORT_HOLD_DAYS = 3  # 달력 기준. 금요일에 사서 월요일에 판 것까지 단타로 본다


def is_beast(ctx: Mapping[str, Any] | None) -> bool:
    return bool(ctx) and ctx.get(MODE_KEY) == BEAST


def plan_error(
    target_price: float | None, stop_price: float | None, horizon_days: int | None
) -> str | None:
    """매수 계획이 모드 규칙에 어긋나면 사용자에게 보여줄 한 줄. 통과면 None."""
    if target_price is None or stop_price is None or horizon_days is None:
        missing = [
            name
            for name, v in (
                ("목표가", target_price),
                ("손절가", stop_price),
                ("기간(일)", horizon_days),
            )
            if v is None
        ]
        return f"야수의 심장 모드는 {'·'.join(missing)} 없이는 판정하지 않아요. 숫자로 적어 주세요."
    if not 1 <= horizon_days <= MAX_HORIZON_DAYS:
        return (
            f"야수의 심장은 1~{MAX_HORIZON_DAYS}거래일 단타예요. "
            "더 길게 볼 거면 일반 상담으로 진행하세요."
        )
    if stop_price >= target_price:
        return "손절가가 목표가보다 높거나 같아요. 숫자를 확인해 주세요."
    return None


def is_short_hold(c: Case) -> bool:
    """단타 표시는 없지만 실제로 SHORT_HOLD_DAYS 안에 청산한 매수."""
    return (
        c.side == "buy"
        and c.win is not None
        and c.holding_days is not None
        and c.holding_days <= SHORT_HOLD_DAYS
    )


def same_mode(query: Case, history: Iterable[Case]) -> list[Case]:
    """단타 상담은 단타 전적(단타 모드 + 짧게 끝낸 매수)과, 일반 상담은 그 밖의 매매와 비교한다."""
    if is_beast(query.context):
        return [c for c in history if is_beast(c.context) or is_short_hold(c)]
    return [c for c in history if not is_beast(c.context)]


def weekdays_since(start: date, today: date) -> int:
    """start 다음 날부터 today까지의 평일 수 (휴장일은 모른다 — 하루쯤 넉넉히 센다)."""
    days = (today - start).days
    return sum(1 for i in range(1, days + 1) if (start + timedelta(days=i)).weekday() < 5)


def overstay_days(horizon_days: int | None, decided_on: date, today: date) -> int:
    """단타 계획 기간을 며칠(평일) 넘겼나. 안 넘겼으면 0."""
    if horizon_days is None:
        return 0
    return max(weekdays_since(decided_on, today) - horizon_days, 0)
