from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    ColumnElement,
    Date,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    Text,
    case,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from app.books import MINE, ORIGIN_KEY, PAPER, SCREEN, book_of
from app.db import Base

# Postgres에선 JSONB(->> 질의·인덱싱), SQLite에선 내장 JSON — 같은 모델이 양쪽에서 돈다
JSONCol = JSON().with_variant(JSONB(), "postgresql")


class MoneyType(TypeDecorator[Decimal]):
    """금액. Postgres는 NUMERIC(18,6), SQLite는 TEXT로 저장해 Decimal 정밀도를 보존한다.

    SQLite의 NUMERIC은 float(REAL)로 저장돼 FIFO 수량 비교가 미세하게 어긋날 수 있다.
    금액을 SQL에서 비교·정렬하는 곳은 없으므로 TEXT 저장이 안전하다.
    """

    impl = Numeric(18, 6)
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect):
        if dialect.name == "sqlite":
            return dialect.type_descriptor(String(40))
        return dialect.type_descriptor(Numeric(18, 6))

    def process_bind_param(self, value, dialect: Dialect):
        if dialect.name == "sqlite" and value is not None:
            return str(value)
        return value

    def process_result_value(self, value, dialect: Dialect):
        if dialect.name == "sqlite" and value is not None:
            return Decimal(value)
        return value


Money = MoneyType()


class UTCDateTime(TypeDecorator[datetime]):
    """시각(시간대 포함). Postgres는 timestamptz, SQLite는 UTC로 바꿔 저장하고 읽을 때 UTC를 붙인다.

    SQLite는 시간대를 버리고 저장하므로 그대로 두면 읽은 값이 naive가 되어
    datetime.now(UTC)와 빼는 순간 TypeError가 난다 (재계산 신선도·/health).
    server_default의 CURRENT_TIMESTAMP도 UTC라 같은 규칙으로 읽힌다.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect: Dialect):
        if dialect.name == "sqlite" and value is not None and value.tzinfo is not None:
            return value.astimezone(UTC).replace(tzinfo=None)
        return value

    def process_result_value(self, value, dialect: Dialect):
        if dialect.name == "sqlite" and value is not None and value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value


class Decision(Base):
    """매매 결정 1건: 왜(이유·감정) + 계획 + 당시 상황(context) + 결과(outcome)."""

    __tablename__ = "decisions"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    side: Mapped[str] = mapped_column(String(4))  # buy | sell
    source: Mapped[str] = mapped_column(String(16))  # consult | csv | manual
    decided_on: Mapped[date] = mapped_column(Date, index=True)

    reason_text: Mapped[str | None] = mapped_column(Text)
    reason_tags: Mapped[list[str]] = mapped_column(JSONCol, default=list)
    emotion: Mapped[str | None] = mapped_column(String(16))
    conviction: Mapped[int | None]  # 1~5
    target_price: Mapped[Decimal | None] = mapped_column(Money)
    stop_price: Mapped[Decimal | None] = mapped_column(Money)
    horizon_days: Mapped[int | None]
    tagged_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    context: Mapped[dict[str, Any] | None] = mapped_column(JSONCol)  # 결정 시점 시장 지표
    outcome: Mapped[dict[str, Any] | None] = mapped_column(JSONCol)  # 결과 지표

    # recommend | caution | against | insufficient
    verdict: Mapped[str | None] = mapped_column(String(16))
    win_prob: Mapped[float | None]
    similar_ids: Mapped[list[int]] = mapped_column(JSONCol, default=list)
    # 판정 당시 근거(표본 수·신뢰구간·패턴·경고). 데이터가 늘어도 그때 본 판정을 보존한다
    verdict_detail: Mapped[dict[str, Any] | None] = mapped_column(JSONCol)
    user_action: Mapped[str] = mapped_column(
        String(16), default="executed"
    )  # executed|skipped|pending
    # 판정과 다르게(비추천인데 삼, 추천인데 안 삼) 결정했을 때 남긴 한 줄 이유
    action_note: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now())

    fills: Mapped[list["Fill"]] = relationship(back_populates="decision")
    messages: Mapped[list["ConsultMessage"]] = relationship(
        back_populates="decision", order_by="ConsultMessage.id", cascade="all, delete-orphan"
    )

    @hybrid_property
    def book(self) -> str:
        """어느 장부인가: 내 거래·가상매매·봇 (app/books.py). 쿼리에서도 `Decision.book == MINE`."""
        return book_of(self.context)

    @book.inplace.expression
    @classmethod
    def _book_expression(cls) -> ColumnElement[str]:
        origin = cls.context[ORIGIN_KEY].as_string()
        return case((origin == SCREEN, SCREEN), (origin == PAPER, PAPER), else_=MINE)


class ConsultMessage(Base):
    """상담 대화 1턴. content는 Claude API 메시지 content 그대로(블록 목록) 저장해 재전송한다."""

    __tablename__ = "consult_messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    decision_id: Mapped[int] = mapped_column(
        ForeignKey("decisions.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(16))  # user | assistant
    content: Mapped[list[dict[str, Any]]] = mapped_column(JSONCol)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now())

    decision: Mapped[Decision] = relationship(back_populates="messages")


class Fill(Base):
    """실제 체결 1건 (CSV 한 줄 또는 수동 입력)."""

    __tablename__ = "fills"

    id: Mapped[int] = mapped_column(primary_key=True)
    decision_id: Mapped[int | None] = mapped_column(
        ForeignKey("decisions.id", ondelete="SET NULL"), index=True
    )
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    side: Mapped[str] = mapped_column(String(4))
    trade_date: Mapped[date] = mapped_column(Date)
    seq: Mapped[int] = mapped_column(default=0)  # 같은 날 체결 순서
    price: Mapped[Decimal] = mapped_column(Money)
    quantity: Mapped[Decimal] = mapped_column(Money)
    fee: Mapped[Decimal] = mapped_column(Money, default=Decimal(0))
    dedup_key: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now())

    decision: Mapped[Decision | None] = relationship(back_populates="fills")

    @property
    def book(self) -> str:
        return self.decision.book if self.decision is not None else MINE


class LotMatch(Base):
    """FIFO로 매칭된 매수 체결 ↔ 매도 체결 수량 (주식 분할 보정 후 '지금 기준' 수량)."""

    __tablename__ = "lot_matches"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    # 차트(짝 체결 찾기)·상세 화면이 fill id로 조회한다 — FK 인덱스가 없으면 전체 스캔
    buy_fill_id: Mapped[int] = mapped_column(ForeignKey("fills.id", ondelete="CASCADE"), index=True)
    sell_fill_id: Mapped[int] = mapped_column(
        ForeignKey("fills.id", ondelete="CASCADE"), index=True
    )
    quantity: Mapped[Decimal] = mapped_column(Money)


class PriceBar(Base):
    """일봉 캐시. close는 실제 체결가와 비교용, adj_close는 기간 수익률 계산용."""

    __tablename__ = "price_bars"

    ticker: Mapped[str] = mapped_column(String(16), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    close: Mapped[float]
    adj_close: Mapped[float]
    volume: Mapped[int] = mapped_column(BigInteger)


class PriceCoverage(Base):
    """티커별로 이미 받아 둔 시세 기간 (휴장일 때문에 bar 유무만으로는 판단 불가)."""

    __tablename__ = "price_coverage"

    ticker: Mapped[str] = mapped_column(String(16), primary_key=True)
    start: Mapped[date] = mapped_column(Date)
    end: Mapped[date] = mapped_column(Date)
    # 주식 분할 이력 [[분할일 ISO, 비율], ...]. 시세를 새로 받을 때 함께 갱신. None이면 아직 모름
    splits: Mapped[list[list[Any]] | None] = mapped_column(JSONCol)


class JobRun(Base):
    """재계산 같은 배치 작업의 실행 기록. /health 와 보유 현황에서 '언제 갱신됐나'를 보여 준다."""

    __tablename__ = "job_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(32), index=True)  # recompute | ...
    ran_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now())
    ok: Mapped[bool] = mapped_column(default=True)
    message: Mapped[str | None] = mapped_column(Text)  # 경고 요약
