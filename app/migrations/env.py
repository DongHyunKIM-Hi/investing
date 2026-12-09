from logging.config import fileConfig

from sqlalchemy import Connection, engine_from_config, inspect, pool

from alembic import context

from app import models  # noqa: F401  (모델 등록)
from app.config import settings
from app.db import Base

config = context.config

# 앱이 부를 때(app.schema.ensure_schema)는 ini 없이 Config를 만들어 앱 로깅을 덮어쓰지 않는다
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata
# ConfigParser를 거치므로 %는 %%로 (퍼센트 인코딩된 비밀번호 p%40ss 같은 URL이 ValueError로 죽지 않게)
config.set_main_option("sqlalchemy.url", settings.database_url.replace("%", "%%"))


def run_migrations_offline() -> None:
    """SQL 스크립트만 출력하는 오프라인 모드 (DB 연결 없음)."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=url is not None and url.startswith("sqlite"),
    )

    with context.begin_transaction():
        context.run_migrations()


def _run(connection: Connection) -> None:
    # SQLite는 ALTER가 빈약해 컬럼 변경을 '새 테이블 만들고 복사'로 해야 한다 → batch 모드
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=connection.dialect.name == "sqlite",
        # 사용자 정의 타입(MoneyType·UTCDateTime)을 autogenerate가 app.models.X() 로 쓰게
        user_module_prefix="app.models.",
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    given = config.attributes.get("connection")
    if given is not None:  # app.schema.ensure_schema 가 자기 트랜잭션 안에서 부른 경우
        _run(given)
        return

    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        if (
            connection.dialect.name == "sqlite"
            and "alembic_version" not in inspect(connection).get_table_names()
        ):
            # 과거 리비전은 Postgres 전용이라 SQLite에 처음부터 돌리면 안 된다 (app/schema.py 참고)
            raise SystemExit(
                "SQLite DB에 alembic 기록이 없습니다. 먼저 `uv run python -m app.schema`로 "
                "스키마를 만들거나 도장을 찍으세요 (앱·MCP 서버를 한 번 띄워도 됩니다)."
            )
        _run(connection)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
