import logging
from datetime import UTC, datetime

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from app.config import ROOT_DIR, settings
from app.db import SessionLocal
from app.logging_setup import configure_logging
from app.routers import auth, consult, positions, report, trades
from app.services.jobs import RECOMPUTE, is_stale, last_run
from app.web import templates

configure_logging(logging.INFO, settings.log_file)
log = logging.getLogger(__name__)
if settings.insecure_defaults:
    log.warning(
        "기본 비밀값을 쓰고 있습니다. .env에서 바꾸세요: %s", ", ".join(settings.insecure_defaults)
    )

app = FastAPI(title="껄무새 탈출")
PUBLIC_PREFIXES = ("/login", "/static", "/health")


@app.middleware("http")
async def require_login(request: Request, call_next):
    if not request.url.path.startswith(PUBLIC_PREFIXES) and not request.session.get("auth"):
        return RedirectResponse("/login", status_code=303)
    return await call_next(request)


# add_middleware는 나중에 등록한 것이 바깥에서 실행된다: 세션이 로그인 검사보다 먼저 풀려야 함
app.add_middleware(
    SessionMiddleware, secret_key=settings.session_secret, https_only=settings.secure_cookies
)
app.mount("/static", StaticFiles(directory=ROOT_DIR / "app" / "static"), name="static")
app.include_router(auth.router)
app.include_router(trades.router)
app.include_router(consult.router)
app.include_router(positions.router)
app.include_router(report.router)


@app.get("/")
def index():
    return RedirectResponse("/consult", status_code=303)


@app.get("/health")
def health():
    """컨테이너 헬스체크용. DB 연결까지 확인한다."""
    try:
        with SessionLocal() as db:
            db.execute(text("select 1"))
            last = last_run(db, RECOMPUTE)
    except Exception:  # DB가 죽었을 때 503. 공개 응답이라 상세(호스트·사용자명)는 로그에만
        log.exception("health check failed")
        return JSONResponse({"ok": False, "db": "unavailable"}, status_code=503)
    # 재계산이 오래 안 돌았어도 앱은 살아 있으므로 200. 모니터링은 recompute_stale 을 보면 된다
    return {
        "ok": True,
        "last_recompute": last.ran_at.isoformat(timespec="seconds") if last else None,
        "recompute_ok": last.ok if last else None,
        "recompute_stale": is_stale(last, datetime.now(UTC)),
    }


# Starlette 기반 클래스로 등록해야 라우트 미매칭 404(Starlette가 직접 던짐)도 error.html을 탄다.
# fastapi.HTTPException은 이 클래스의 서브클래스라 라우터가 던진 것도 같이 잡힌다.
@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    if request.url.path.startswith("/health"):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    message = exc.detail if isinstance(exc.detail, str) and exc.status_code != 404 else None
    return templates.TemplateResponse(
        request,
        "error.html",
        {"status": exc.status_code, "message": message},
        status_code=exc.status_code,
    )


@app.exception_handler(Exception)
async def server_error(request: Request, exc: Exception):
    # 상세(DB 호스트·사용자명 등이 섞일 수 있음)는 로그에만 — /health와 같은 원칙
    log.exception("unhandled error: %s %s", request.method, request.url.path)
    return templates.TemplateResponse(
        request, "error.html", {"status": 500, "message": None}, status_code=500
    )
