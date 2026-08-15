"""Тесты бизнес-операций против настоящего PostgreSQL."""

import threading
from decimal import Decimal

import pytest
from sqlalchemy import select

from app import service
from app.models import StatusChange, Tender
from app.transitions import TenderStatus, TransitionError


def _make_tender(session, **overrides) -> Tender:
    params = {
        "title": "Поставка серверного оборудования",
        "customer": "ГУП Электросвязь",
        "amount": Decimal("1500000.00"),
        "created_by": "izzatullo",
        "reason": "Заведён из реестра госзакупок",
    }
    params.update(overrides)
    return service.create_tender(session, **params)


def test_create_writes_tender_and_first_history_record(session):
    """Создание тендера обязано оставить след в журнале.

    Без этой записи первый переход draft -> active выглядел бы возникшим
    из ниоткуда: неизвестно, кто и когда завёл тендер.
    """
    tender = _make_tender(session)

    assert tender.id is not None
    assert tender.status is TenderStatus.DRAFT

    history = (
        session.execute(select(StatusChange).where(StatusChange.tender_id == tender.id))
        .scalars()
        .all()
    )

    assert len(history) == 1
    assert history[0].from_status is None
    assert history[0].to_status is TenderStatus.DRAFT
    assert history[0].changed_by == "izzatullo"


def test_amount_keeps_exact_decimal(session):
    """Проверка выбора Numeric вместо Float.

    С Float 1500000.10 сохраняется приближённо и обратно приходит с хвостом.
    Здесь сравнение точное, поэтому тест поймает подмену типа колонки.
    """
    tender = _make_tender(session, amount=Decimal("1500000.10"))
    session.expire_all()

    stored = session.get(Tender, tender.id)
    assert stored.amount == Decimal("1500000.10")


def test_change_status_records_from_and_to(session):
    tender = _make_tender(session)

    service.change_status(
        session,
        tender_id=tender.id,
        target=TenderStatus.ACTIVE,
        changed_by="manager",
        reason="Заявка подана",
    )

    history = service.get_history(session, tender.id)

    assert [h.to_status for h in history] == [TenderStatus.DRAFT, TenderStatus.ACTIVE]
    assert history[1].from_status is TenderStatus.DRAFT
    assert history[1].reason == "Заявка подана"


def test_forbidden_transition_changes_nothing(session):
    """Отклонённый переход не должен оставлять следов.

    Проверяются обе таблицы: и статус, и журнал. Если проверять только статус,
    незамеченной останется лишняя запись в истории.
    """
    tender = _make_tender(session)

    with pytest.raises(TransitionError):
        service.change_status(
            session,
            tender_id=tender.id,
            target=TenderStatus.WON,
            changed_by="manager",
            reason="Попытка перескочить через active",
        )

    session.rollback()
    session.expire_all()

    assert session.get(Tender, tender.id).status is TenderStatus.DRAFT
    assert len(service.get_history(session, tender.id)) == 1


def test_missing_tender_raises_not_found(session):
    with pytest.raises(service.TenderNotFound):
        service.get_tender(session, 999999)

    with pytest.raises(service.TenderNotFound):
        service.change_status(
            session,
            tender_id=999999,
            target=TenderStatus.ACTIVE,
            changed_by="manager",
            reason="Тендера нет",
        )


def test_history_is_deleted_with_tender(session):
    """Проверка ON DELETE CASCADE на уровне базы, а не ORM.

    Удаление идёт прямым SQL мимо ORM — именно так его выполнил бы скрипт
    или руки в psql. Если каскад описан только в relationship, этот тест
    покажет оставшиеся висячие записи.
    """
    from sqlalchemy import text

    tender = _make_tender(session)
    tender_id = tender.id
    session.commit()

    session.execute(text("DELETE FROM tenders WHERE id = :id"), {"id": tender_id})
    session.commit()

    left = (
        session.execute(select(StatusChange).where(StatusChange.tender_id == tender_id))
        .scalars()
        .all()
    )

    assert left == []


def test_database_rejects_invalid_status(session):
    """Проверка того, что ENUM защищает данные в обход приложения.

    Запись идёт сырым SQL, минуя и Pydantic, и SQLAlchemy-модель. Если бы
    колонка была обычной строкой, такая команда прошла бы, и в таблице
    появился бы несуществующий статус.
    """
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    tender = _make_tender(session)
    session.commit()

    with pytest.raises(DBAPIError):
        session.execute(
            text("UPDATE tenders SET status = 'cancelled' WHERE id = :id"),
            {"id": tender.id},
        )
        session.commit()

    session.rollback()


def test_concurrent_status_change_is_serialized(session):
    """Два одновременных перехода не должны оба записаться.

    Это проверка строки with_for_update() в service.change_status.
    Без блокировки оба соединения прочитали бы статус active, оба сочли бы
    переход разрешённым и записали бы по строке в журнал — данные и история
    разошлись бы.

    Сценарий:
    1. Соединение A берёт строку блокировкой и держит её.
    2. Поток B пытается сменить статус и обязан ждать.
    3. Проверяем, что B действительно заблокирован, а не проскочил.
    4. A ставит won и отпускает блокировку.
    5. B просыпается, перечитывает уже won и получает отказ по правилам.
    """
    from app.db import SessionLocal

    tender = _make_tender(session)
    service.change_status(
        session,
        tender_id=tender.id,
        target=TenderStatus.ACTIVE,
        changed_by="manager",
        reason="Заявка подана",
    )
    tender_id = tender.id
    session.commit()

    result: dict[str, object] = {}

    def worker() -> None:
        db = SessionLocal()
        try:
            service.change_status(
                db,
                tender_id=tender_id,
                target=TenderStatus.LOST,
                changed_by="second-manager",
                reason="Параллельная попытка",
            )
            result["outcome"] = "committed"
        except TransitionError as exc:
            result["outcome"] = "rejected"
            result["error"] = str(exc)
        except Exception as exc:  # noqa: BLE001 — любая другая ошибка тоже важна
            result["outcome"] = f"unexpected: {type(exc).__name__}: {exc}"
        finally:
            db.close()

    locker = SessionLocal()
    try:
        # Соединение A берёт блокировку строки и удерживает транзакцию открытой.
        locked = locker.execute(
            select(Tender).where(Tender.id == tender_id).with_for_update()
        ).scalar_one()

        thread = threading.Thread(target=worker)
        thread.start()

        # Ждём заведомо дольше, чем нужно на выполнение запроса без блокировки.
        # Если поток к этому моменту закончил — значит блокировка не работает.
        thread.join(timeout=1.5)
        assert thread.is_alive(), (
            "Поток B не заблокировался на строке. "
            "Похоже, with_for_update() не применяется — параллельные переходы "
            "смогут записаться оба."
        )

        locked.status = TenderStatus.WON
        locker.add(
            StatusChange(
                tender_id=tender_id,
                from_status=TenderStatus.ACTIVE,
                to_status=TenderStatus.WON,
                changed_by="first-manager",
                reason="Победа",
            )
        )
        locker.commit()
    finally:
        locker.close()

    thread.join(timeout=10)
    assert not thread.is_alive(), "Поток B не разблокировался после commit"

    assert (
        result["outcome"] == "rejected"
    ), f"Ожидался отказ второго перехода, получено: {result.get('outcome')}"

    session.expire_all()
    assert session.get(Tender, tender_id).status is TenderStatus.WON

    # В журнале ровно три записи: создание, переход в active, переход в won.
    # Четвёртой (от отклонённой попытки) быть не должно.
    history = service.get_history(session, tender_id)
    assert [h.to_status for h in history] == [
        TenderStatus.DRAFT,
        TenderStatus.ACTIVE,
        TenderStatus.WON,
    ]
