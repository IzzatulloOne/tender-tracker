"""Бизнес-операции над тендером.

Почему этот слой существует отдельно от main.py:
в main.py лежит HTTP — коды ответов, разбор тела запроса, маршруты. Здесь
лежат правила предметной области. Разделение нужно не ради красоты, а ради
теста: правила проверяются вызовом функции с сессией базы, без поднятия
HTTP-клиента. Когда эти два слоя смешаны, любая проверка правил тянет за
собой веб-сервер, и падение теста не отвечает на вопрос, что именно сломалось.
"""

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.events import EventPublisher
from app.models import StatusChange, Tender
from app.transitions import TenderStatus, check_transition


class TenderNotFound(LookupError):
    """Тендера с таким идентификатором нет."""


def create_tender(
    session: Session,
    *,
    title: str,
    customer: str,
    amount: Decimal,
    created_by: str,
    reason: str,
    publisher: EventPublisher | None = None,
) -> Tender:
    """Создаёт тендер и сразу первую запись в истории.

    Почему запись в историю делается уже при создании:
    иначе у первого перехода draft -> active не было бы предыдущего события,
    и по журналу нельзя было бы сказать, когда и кем тендер вообще заведён.
    Журнал, начинающийся со второго события, отвечает на вопрос "кто изменил",
    но не на вопрос "откуда это взялось".
    """
    tender = Tender(
        title=title,
        customer=customer,
        amount=amount,
        status=TenderStatus.DRAFT,
    )
    session.add(tender)

    # flush отправляет INSERT в базу и получает выданный id, но не завершает
    # транзакцию. Id нужен прямо сейчас — на него ссылается запись истории.
    # Если вместо flush сделать commit, то при ошибке на следующем шаге
    # в базе останется тендер без записи в журнале.
    session.flush()

    session.add(
        StatusChange(
            tender_id=tender.id,
            from_status=None,
            to_status=TenderStatus.DRAFT,
            changed_by=created_by,
            reason=reason,
        )
    )

    session.commit()
    session.refresh(tender)

    if publisher is not None:
        # Публикация строго после commit. Если публиковать до него, а
        # транзакция потом откатится, потребители получат событие о переходе,
        # которого в базе нет. Отменить уже отправленное событие нельзя.
        publisher.publish_status_change(
            tender_id=tender.id,
            from_status=None,
            to_status=tender.status.value,
            changed_by=created_by,
            reason=reason,
        )

    return tender


def change_status(
    session: Session,
    *,
    tender_id: int,
    target: TenderStatus,
    changed_by: str,
    reason: str,
    publisher: EventPublisher | None = None,
) -> Tender:
    """Меняет статус тендера и пишет запись в историю в одной транзакции.

    Почему обе записи в одной транзакции:
    если разнести их, то падение между ними оставляет систему в состоянии
    "статус изменился, а кто и почему — неизвестно". Журнал, который можно
    потерять, журналом не является.
    """
    # with_for_update() ставит блокировку строки до конца транзакции.
    #
    # Зачем: без неё два одновременных запроса читают один и тот же статус
    # active, оба видят переход разрешённым, и оба записывают результат.
    # В базе окажется один статус, а в истории — две записи о переходах из
    # active, то есть журнал будет противоречить данным.
    # С блокировкой второй запрос ждёт первый и перечитывает уже новый статус,
    # после чего его переход честно отклоняется правилами.
    #
    # Это поведение проверяется тестом с двумя параллельными соединениями,
    # а не принимается на веру.
    stmt = select(Tender).where(Tender.id == tender_id).with_for_update()
    tender = session.execute(stmt).scalar_one_or_none()

    if tender is None:
        raise TenderNotFound(f"Тендер {tender_id} не найден")

    previous = tender.status

    # Проверка правил до записи. Бросает TransitionError, транзакция при этом
    # ничего не изменила.
    check_transition(previous, target)

    tender.status = target
    session.add(
        StatusChange(
            tender_id=tender.id,
            from_status=previous,
            to_status=target,
            changed_by=changed_by,
            reason=reason,
        )
    )

    session.commit()
    session.refresh(tender)

    if publisher is not None:
        publisher.publish_status_change(
            tender_id=tender.id,
            from_status=previous.value,
            to_status=target.value,
            changed_by=changed_by,
            reason=reason,
        )

    return tender


def get_tender(session: Session, tender_id: int) -> Tender:
    tender = session.get(Tender, tender_id)
    if tender is None:
        raise TenderNotFound(f"Тендер {tender_id} не найден")
    return tender


def list_tenders(
    session: Session,
    *,
    status: TenderStatus | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[Tender]:
    """Список тендеров.

    Почему limit есть всегда, а не только по запросу клиента:
    выдача без ограничения работает ровно до того дня, когда строк станет
    много, и ломается сразу и у базы, и у клиента. Верхняя граница проверяется
    в схеме запроса.
    """
    stmt = select(Tender).order_by(Tender.id.desc()).limit(limit).offset(offset)
    if status is not None:
        stmt = stmt.where(Tender.status == status)
    return list(session.execute(stmt).scalars().all())


def get_history(session: Session, tender_id: int) -> list[StatusChange]:
    """История изменений тендера по возрастанию времени.

    Существование тендера проверяется отдельно: пустой список — это законный
    ответ для тендера без изменений, и он не должен выглядеть так же, как
    ответ для несуществующего тендера.
    """
    get_tender(session, tender_id)

    stmt = (
        select(StatusChange)
        .where(StatusChange.tender_id == tender_id)
        .order_by(StatusChange.changed_at, StatusChange.id)
    )
    return list(session.execute(stmt).scalars().all())
