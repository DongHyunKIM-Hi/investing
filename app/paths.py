"""파일 위치 — 패키지에 든 파일과 사용자 데이터를 나눈다 (ADR-0004).

- 패키지 파일(템플릿·정적 파일·상담 지침·마이그레이션): 언제나 이 패키지 폴더(`PKG_DIR`) 기준
- 사용자 데이터(DB·.env·업로드·로그·백업): 데이터 홈(`HOME_DIR`) 기준
    · 리포에서 실행(개발·라이브 운영): 리포 폴더 — 지금까지와 같다 (data/ggeol.db, .env)
    · 설치본(uv tool install·uvx): ~/.ggeol — 패키지 폴더(site-packages)에는 아무것도 쓰지 않는다
    · GGEOL_HOME 환경 변수가 있으면 그것이 우선

설정(app.config)보다 먼저 import돼야 하므로 다른 app 모듈을 import하지 않는다.
"""

import os
from collections.abc import Mapping
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent
REPO_DIR = PKG_DIR.parent


def is_checkout(root: Path = REPO_DIR) -> bool:
    """리포 체크아웃(편집 설치 포함)에서 돌고 있나. 설치본이면 root가 site-packages라 False."""
    return (root / "pyproject.toml").is_file() and (root / "app" / "__init__.py").is_file()


def data_home(env: Mapping[str, str] | None = None, root: Path = REPO_DIR) -> Path:
    if given := (os.environ if env is None else env).get("GGEOL_HOME"):
        return Path(given).expanduser().resolve()
    return root if is_checkout(root) else Path.home() / ".ggeol"


HOME_DIR = data_home()
