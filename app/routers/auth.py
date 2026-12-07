import hmac
import logging
import time
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.config import settings
from app.web import templates

log = logging.getLogger(__name__)
router = APIRouter()


FAIL_DELAY = 1.5  # 틀릴 때마다 기다리게 해서 무차별 대입을 느리게 한다 (1인용이라 이 정도로 충분)


def client_ip(request: Request) -> str:
    """로그용 접속 IP. 프록시(Caddy) 뒤에서는 X-Forwarded-For의 첫 값이 실제 클라이언트."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "?"


def _page(request: Request, error: str | None, status: int = 200):
    return templates.TemplateResponse(
        request,
        "login.html",
        {"error": error, "insecure": settings.insecure_defaults},
        status_code=status,
    )


@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    return _page(request, None)


@router.post("/login")
def login(request: Request, password: Annotated[str, Form()]):
    if not hmac.compare_digest(password.encode(), settings.app_password.encode()):
        log.warning("로그인 실패: ip=%s", client_ip(request))  # 반복되면 침입 시도 신호
        time.sleep(FAIL_DELAY)
        return _page(request, "비밀번호가 틀렸습니다", 401)
    request.session["auth"] = True
    return RedirectResponse("/", status_code=303)


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)
