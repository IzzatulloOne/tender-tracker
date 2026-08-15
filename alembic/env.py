"""Точка входа Alembic.

Зачем миграции, если таблиц всего две:
create_all() создаёт схему только на пустой базе. Вторая версия схемы
накатывается уже на базу с данными, и там нужен именно упорядоченный набор
шагов с возможностью отката. Момент, когда миграции понадобятся, наступает
не в начале проекта, а в тот день, когда данные удалять уже нельзя, —
поэтому ставятся сразу.
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.config import get_settings
from app.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Строка подключения берётся из окружения, а не из alembic.ini.
# Так миграции и приложение всегда смотрят в одну и ту же базу.
config.set_main_option("sqlalchemy.url", get_settings().database_url)

# target_metadata нужен для autogenerate: alembic сравнивает описанные модели
# с фактической схемой базы и показывает расхождение.
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
