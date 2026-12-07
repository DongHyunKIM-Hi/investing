"""야수의 심장: 하이리스크 1~2거래일 단타 전용 상담 모드 (순수 함수).

종목은 사용자가 가져온다 — 앱은 종목을 추천하지 않는다 (ROADMAP '하지 않을 것').
이 모드가 강제하는 것은 두 가지뿐이다:
- 계획 필수: 목표가·손절가·기간(1~2거래일) 없이는 판정하지 않는다
- 단타는 단타끼리: 유사 전적·패턴 비교에서 일반 매매와 섞지 않는다 (보유 기간이 다르면 통계 오염)

모드는 Decision.context["mode"] = "beast"로 저장한다 (마이그레이션 불필요, Case.context로 전달).
알려진 한계: 시세가 일봉뿐이라 장중 손절가 터치는 못 본다 — 계획 준수 판정은 종가 기준 근사.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from app.services.engine.case import Case

MODE_KEY = "mode"
BEAST = "beast"
MAX_HORIZON_DAYS = 2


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


def same_mode(query: Case, history: Iterable[Case]) -> list[Case]:
    """단타는 단타끼리, 일반은 일반끼리만 비교한다."""
    want = is_beast(query.context)
    return [c for c in history if is_beast(c.context) == want]
