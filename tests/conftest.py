"""Общие фикстуры.

Почему тесты идут против настоящих PostgreSQL и Redis, а не против SQLite
и заглушки:
проверяемые здесь вещи в SQLite просто не существуют. SELECT ... FOR UPDATE,
тип ENUM, ON DELETE CASCADE и потоки Redis — это поведение конкретных СУБД.
Тест на заглушке проверял бы заглушку и был бы зелёным при неработающем коде.
Оба сервиса и так поднимаются одной командой в docker-compose, поэтому цена
такого решения — ноль.
"""

import os
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session", autouse=True)
def _apply_migrations() -> None:
    """Схема создаётся тем же alembic, что и в проде.

    Здесь намеренно не используется Base.metadata.create_all(). Иначе тесты
    проверяли бы схему, описанную в моделях, а в прод уезжала бы схема,
    описанная в миграциях, и расхождение между ними никто бы не заметил.
    Так миграция проверяется на каждом прогоне тестов.
    """
    result = subprocess.run(
        ["alembic", "upgrade", "head"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        env=os.environ.copy(),
    )
    if result.returncode != 0:
        pytest.fail(
            "alembic upgrade head упал:\n" f"STDOUT:\n{result.stdout}\n" f"STDERR:\n{result.stderr}"
        )


@pytest.fixture()
def session():
    """Сессия SQLAlchemy для проверок и подготовки данных."""
    from app.db import SessionLocal

    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _clean_tables():
    """Каждый тест начинается с пустых таблиц.

    TRUNCATE ... CASCADE, а не DELETE: он не сканирует таблицу построчно
    и сразу снимает данные в связанной таблице истории.
    RESTART IDENTITY сбрасывает счётчик id, иначе тесты, сравнивающие
    идентификаторы, зависели бы от порядка запуска.
    """
    from app.db import engine

    with engine.begin() as conn:
        conn.execute(text("TRUNCATE tenders, tender_status_changes RESTART IDENTITY CASCADE"))
    yield


@pytest.fixture()
def publisher():
    from app.config import get_settings
    from app.events import EventPublisher

    settings = get_settings()
    pub = EventPublisher(settings)
    # Поток чистится до теста, а не после: если предыдущий тест упал на
    # середине, мусор всё равно не попадёт в текущий.
    pub._client.delete(settings.events_stream)
    return pub


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient

    from app.main import app

    # with-блок обязателен: без него FastAPI не выполняет lifespan,
    # и app.state.publisher останется несозданным.
    with TestClient(app) as test_client:
        yield test_client
