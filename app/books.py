"""장부: 내 거래(mine), 사람의 연습 가상매매(paper), 스크리너 봇의 가상 거래(screen)를 나눈다.

봇 거래는 하루 최대 20건씩 쌓이는 기계적 규칙의 매매라, 섞이면 '내 과거 승률'이 봇의 승률이 되고
같은 종목의 평단·FIFO도 틀어진다. 어느 장부인지는 결정의 context.origin 하나로 정한다
(봇이 상담을 만들 때 찍는다, docs/ops-log.md). 표시가 없으면 모두 내 거래다.
가상매매(paper)는 2026-12-02~08의 사람 상담처럼 실제 돈이 안 나간 연습 기록이다 — 실제 체결과 같은
종목이면 FIFO 짝이 섞이므로 따로 둔다 (같은 context.origin에 "paper").
체결은 붙어 있는 결정의 장부를 따른다. DB에서 거를 때는 `Decision.book == MINE`.
"""

from collections.abc import Mapping
from typing import Any

ORIGIN_KEY = "origin"
MINE = "mine"
PAPER = "paper"
SCREEN = "screen"
BOOKS = {MINE: "내 거래", PAPER: "가상매매", SCREEN: "봇 가상 거래"}


def book_of(context: Mapping[str, Any] | None) -> str:
    origin = context.get(ORIGIN_KEY) if context else None
    return origin if origin in (PAPER, SCREEN) else MINE


def as_book(raw: str) -> str:
    """주소창 값 → 장부. 모르는 값이면 내 거래."""
    return raw if raw in BOOKS else MINE
