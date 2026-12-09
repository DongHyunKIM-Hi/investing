from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT_DIR / ".env", extra="ignore")

    # 기본은 SQLite 파일 하나 (ADR-0003). Postgres를 쓰려면 postgresql+psycopg://... 로 바꾼다
    database_url: str = "sqlite:///data/ggeol.db"
    app_password: str = "change-me"
    session_secret: str = "dev-secret-change-me"
    anthropic_api_key: str = ""
    api_token: str = ""  # 읽기 전용 /api/v1 의 Bearer 토큰. 비우면 API는 전부 401
    secure_cookies: bool = False  # HTTPS 뒤에 둘 때 True (세션 쿠키에 Secure 플래그)
    consult_model: str = "claude-opus-5-5"
    consult_effort: str = "low"  # 대화형 상담은 짧은 응답 위주라 낮은 effort로 충분
    upload_dir: Path = ROOT_DIR / "data" / "uploads"
    log_file: Path | None = None  # 있으면 앱·cron 스크립트 로그를 이 파일에도 남김 (5MB×5 회전)

    @field_validator("database_url", mode="after")
    @classmethod
    def _anchor_sqlite_path(cls, v: str) -> str:
        """SQLite 상대 경로는 실행 위치가 아니라 프로젝트 기준 — cron·MCP·터미널이 같은 파일."""
        prefix = "sqlite:///"
        path = v.removeprefix(prefix)
        if not v.startswith(prefix) or path in ("", ":memory:") or Path(path).is_absolute():
            return v
        return prefix + str(ROOT_DIR / path)

    @field_validator("log_file", mode="after")
    @classmethod
    def _anchor_log_file(cls, v: Path | None) -> Path | None:
        """상대 경로는 실행 위치가 아니라 프로젝트 기준.

        cron이 다른 디렉터리에서 돌아도 같은 파일에 쓴다.
        ."""
        return v if v is None or v.is_absolute() else ROOT_DIR / v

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
