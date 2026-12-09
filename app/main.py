import logging
from datetime import UTC, datetime

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from app.config import settings
from app.db import SessionLocal, engine
from app.logging_setup import configure_logging
from app.paths import PKG_DIR
from app.routers import api, auth, consult, positions, report, trades
from app.schema import ensure_schema
from app.services.jobs import RECOMPUTE, is_stale, last_run
from app.web import templates

configure_logging(logging.INFO, settings.log_file)
log = logging.getLogger(__name__)
if settings.insecure_defaults:
    log.warning(
        "기본 비밀값을 쓰고 있습니다. .env에서 바꾸세요: %s", ", ".join(settings.insecure_defaults)
    )

app = FastAPI(title="껄무새 탈출")
# /api는 세션 로그인 대신 자체 Bearer 토큰 인증을 쓴다 (routers/api.py)
PUBLIC_PREFIXES = ("/login", "/static", "/health", "/api")


@app.middleware("http")
async def require_login(request: Request, call_next):
    if not request.url.path.startswith(PUBLIC_PREFIXES) and not request.session.get("auth"):
        return RedirectResponse("/login", status_code=303)
    return await call_next(request)


# 보안 헤더. script-src에 'unsafe-inline'/'unsafe-eval'을 두는 이유: 템플릿의 인라인 핸들러
# 3곳(oninput·onclick·history.back)과 htmx hx-on이 필요로 한다. XSS 1차 방어는 Jinja 자동
# 이스케이프이고, CSP의 실익은 form-action·frame-ancestors·connect-src·object-src 쪽이다.
# HSTS는 앞단 HTTPS 프록시(Caddy) 책임. CSRF 토큰 생략 판단은 README '위협 모델' 참고.
CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
    "form-action 'self'; frame-ancestors 'none'; base-uri 'self'; object-src 'none'"
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("Content-Security-Policy", CSP)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


# add_middleware는 나중에 등록한 것이 바깥에서 실행된다: 세션이 로그인 검사보다 먼저 풀려야 함
# CSRF 토큰은 없다: 1인용 + 세션 쿠키 SameSite=Lax(크로스 사이트 POST에 쿠키 미전송)
# + CSP form-action 'self' + 모든 쓰기 라우트가 로그인 세션 필요 — README '위협 모델' 단락 참고
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.session_secret,
    https_only=settings.secure_cookies,
    same_site="lax",
    max_age=14 * 24 * 3600,  # 2주. 1인용이라 길게 두되 무기한은 피한다
)
app.mount("/static", StaticFiles(directory=PKG_DIR / "static"), name="static")
app.include_router(auth.router)
app.include_router(trades.router)
app.include_router(consult.router)
app.include_router(positions.router)
app.include_router(report.router)
app.include_router(api.router)

# SQLite(기본): 첫 실행에 파일·테이블을 만들고, 이후엔 밀린 마이그레이션을 적용한다 (ADR-0003).
# Postgres는 기존대로 `alembic upgrade head`가 스키마를 관리하므로 여기서 건드리지 않는다.
ensure_schema(engine)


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
    if request.url.path.startswith(("/health", "/api")):  # 기계가 읽는 경로는 JSON 그대로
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
