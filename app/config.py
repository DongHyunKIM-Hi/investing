from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.paths import HOME_DIR

# 사용자 데이터(.env·DB·업로드·로그)는 데이터 홈 기준 (ADR-0004)
# — 리포 실행이면 리포 폴더, 설치본이면 ~/.ggeol


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=HOME_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    # 기본은 SQLite 파일 하나 (ADR-0003). Postgres를 쓰려면 postgresql+psycopg://... 로 바꾼다
    database_url: str = "sqlite:///data/ggeol.db"
    app_password: str = "change-me"
    session_secret: str = "dev-secret-change-me"
    anthropic_api_key: str = ""
    # 메리츠증권 Open API (ggeol meritz: 체결 내역 가져오기, 조회 전용). 실계좌 키라 .env에만 둔다
    meritz_app_key: str = ""
    meritz_app_secret: str = ""
    api_token: str = ""  # 읽기 전용 /api/v1 의 Bearer 토큰. 비우면 API는 전부 401
    secure_cookies: bool = False  # HTTPS 뒤에 둘 때 True (세션 쿠키에 Secure 플래그)
    consult_model: str = "claude-opus-5-5"
    consult_effort: str = "low"  # 대화형 상담은 짧은 응답 위주라 낮은 effort로 충분
    upload_dir: Path = HOME_DIR / "data" / "uploads"
    log_file: Path | None = None  # 있으면 앱·cron 스크립트 로그를 이 파일에도 남김 (5MB×5 회전)

    @field_validator("database_url", mode="after")
    @classmethod
    def _anchor_sqlite_path(cls, v: str) -> str:
        """SQLite 상대 경로는 실행 위치가 아니라 데이터 홈 기준 — MCP·터미널이 같은 파일."""
        prefix = "sqlite:///"
        path = v.removeprefix(prefix)
        if not v.startswith(prefix) or path in ("", ":memory:") or Path(path).is_absolute():
            return v
        # SQLAlchemy는 URL 경로의 %XX를 풀고 ? 뒤를 쿼리로 읽는다 — 폴더 이름에 든 %·?가 그대로면
        # 다른 파일을 연다 (공백·한글·# 은 그대로 둬도 된다)
        return prefix + str(HOME_DIR / path).replace("%", "%25").replace("?", "%3F")

    @field_validator("log_file", mode="after")
    @classmethod
    def _anchor_log_file(cls, v: Path | None) -> Path | None:
        """상대 경로는 실행 위치가 아니라 데이터 홈 기준 — 어디서 돌아도 같은 파일."""
        return v if v is None or v.is_absolute() else HOME_DIR / v

    @property
    def insecure_defaults(self) -> list[str]:
        """바꾸지 않은 기본 비밀값. 로그인 화면과 시작 로그에 경고로 보여 준다."""
        names = []
        if self.app_password in ("", "change-me"):
            names.append("APP_PASSWORD")
        if self.session_secret in ("", "dev-secret-change-me"):
            names.append("SESSION_SECRET")
        return names


settings = Settings()
