FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1
WORKDIR /srv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .
RUN uv sync --frozen --no-dev
EXPOSE 8000
# DB를 먼저 준비하고 서버를 띄운다 (SQLite: 첫 실행 생성·밀린 마이그레이션 / Postgres: alembic upgrade head)
CMD ["sh", "-c", "uv run python -m app.schema && uv run uvicorn app.main:app --host 0.0.0.0 --port 8000"]
