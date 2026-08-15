"""Тесты ленты событий в Redis.

Главный тест здесь — последний: падение Redis не должно ломать смену статуса.
Это утверждение из комментария в app/events.py, и оно проверяется, а не
принимается на веру.
"""

from decimal import Decimal

from app import service
from app.transitions import TenderStatus


def _make_tender(session, publisher=None):
    return service.create_tender(
        session,
        title="Поставка серверного оборудования",
        customer="ГУП Электросвязь",
        amount=Decimal("1500000.00"),
        created_by="izzatullo",
        reason="Заведён из реестра госзакупок",
        publisher=publisher,
    )


def test_status_change_lands_in_stream(session, publisher):
    tender = _make_tender(session, publisher)

    service.change_status(
        session,
        tender_id=tender.id,
        target=TenderStatus.ACTIVE,
        changed_by="manager",
        reason="Заявка подана",
        publisher=publisher,
    )

    events = publisher.read_recent()

    # Порядок обратный: read_recent отдаёт новые сверху.
    assert len(events) == 2
    assert events[0]["to_status"] == "active"
    assert events[0]["from_status"] == "draft"
    assert events[0]["changed_by"] == "manager"
    assert events[0]["tender_id"] == str(tender.id)


def test_creation_event_has_empty_from_status(session, publisher):
    """Redis хранит только строки, NULL в нём нет.

    Пустая строка здесь означает "предыдущего статуса не было".
    """
    _make_tender(session, publisher)

    events = publisher.read_recent()

    assert events[0]["from_status"] == ""
    assert events[0]["to_status"] == "draft"


def test_stream_is_bounded(session, publisher):
    """Поток обрезается по maxlen и не растёт бесконечно.

    Redis держит данные в памяти, а лента событий пополняется на каждое
    изменение. Без ограничения контейнер рано или поздно упрётся в память.
    Источник правды — таблица истории в PostgreSQL, поэтому терять хвост
    ленты безопасно.
    """
    publisher._settings.events_maxlen = 5

    for i in range(30):
        publisher.publish_status_change(
            tender_id=i,
            from_status="draft",
            to_status="active",
            changed_by="manager",
            reason="Нагрузка",
        )

    length = publisher._client.xlen(publisher._settings.events_stream)

    # Сравнение точное, а не "меньше 30".
    #
    # Первая версия этого теста проверяла только `length < 30` и покраснела:
    # с приблизительной обрезкой в потоке осталось ровно 30 записей из 30.
    # Проверка "меньше исходного" вообще слабая — она прошла бы и при 29
    # записях, то есть при фактически неработающем ограничении.
    # После перехода на точную обрезку граница детерминирована, и тест
    # проверяет ровно её.
    assert length == 5, f"Ожидалось 5 записей при maxlen=5, в потоке {length}"


def test_redis_failure_does_not_break_status_change(session):
    """Ключевая проверка разделения ответственности.

    Redis направлен на закрытый порт. Смена статуса обязана пройти и
    записаться в PostgreSQL, а публикация — просто вернуть False.

    Если этот тест покраснеет, значит отказ вспомогательного сервиса
    останавливает основную операцию, то есть Redis стал точкой отказа
    для всей системы.
    """
    from app.config import Settings
    from app.events import EventPublisher

    broken = Settings()
    # Порт 6390 в docker-compose никем не занят — соединение сразу отвергается,
    # без ожидания таймаута.
    broken.redis_url = "redis://127.0.0.1:6390/0"
    broken_publisher = EventPublisher(broken)

    tender = _make_tender(session, broken_publisher)

    result = service.change_status(
        session,
        tender_id=tender.id,
        target=TenderStatus.ACTIVE,
        changed_by="manager",
        reason="Заявка подана при мёртвом Redis",
        publisher=broken_publisher,
    )

    assert result.status is TenderStatus.ACTIVE

    history = service.get_history(session, tender.id)
    assert [h.to_status for h in history] == [TenderStatus.DRAFT, TenderStatus.ACTIVE]

    assert broken_publisher.publish_status_change(1, None, "draft", "kto", "pochemu") is False


def test_publisher_ping_reports_dead_redis():
    """ping должен возвращать False, а не бросать исключение.

    /health вызывает его напрямую, и исключение оттуда превратилось бы
    в 500 вместо осмысленного 503 с телом ответа.
    """
    from app.config import Settings
    from app.events import EventPublisher

    broken = Settings()
    broken.redis_url = "redis://127.0.0.1:6390/0"

    assert EventPublisher(broken).ping() is False
