"""HTTP-слой: маршруты, коды ответов, преобразование ошибок.

Здесь нет бизнес-правил — они в app/service.py и app/transitions.py.
Задача этого модуля ровно одна: перевести HTTP-запрос в вызов сервиса,
а исключение сервиса — в понятный код ответа.
"""

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status as http_status
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import service
from app.config import get_settings
from app.db import get_session
from app.events import EventPublisher
from app.schemas import ErrorOut, StatusChangeOut, StatusUpdate, TenderCreate, TenderOut
from app.transitions import TenderStatus, TransitionError


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Клиент Redis создаётся один раз на всё приложение.

    Создавать его на каждый запрос — значит открывать TCP-соединение на каждый
    запрос. Клиент redis-py держит внутри пул соединений и рассчитан именно
    на переиспользование.
    """
    app.state.publisher = EventPublisher(get_settings())
    yield


app = FastAPI(
    title="Tender Tracker",
    description="Сервис трекинга статусов тендеров с журналом изменений",
    version="1.0.0",
    lifespan=lifespan,
)


def get_publisher(request: Request) -> EventPublisher:
    return request.app.state.publisher


# get_session отдаёт сессию на один запрос, см. комментарий в app/db.py.
SessionDep = Depends(get_session)
PublisherDep = Depends(get_publisher)


@app.get("/health", tags=["service"])
def health(session: Session = SessionDep, publisher: EventPublisher = PublisherDep) -> dict:
    """Проверка живости, которая реально ходит в зависимости.

    Ответ "ok" на пустом обработчике означает лишь то, что процесс запущен.
    Такой health-check бесполезен: контейнер считается здоровым, когда база
    недоступна. Здесь выполняется настоящий запрос к PostgreSQL и ping в Redis.

    Код 503 при недоступности зависимости нужен, чтобы docker compose и любой
    балансировщик видели отказ по коду ответа, а не разбирали тело.
    """
    try:
        session.execute(text("SELECT 1"))
        db_ok = True
    except Exception:  # noqa: BLE001 — здесь важен сам факт отказа, а не его тип
        db_ok = False

    redis_ok = publisher.ping()

    body = {
        "status": "ok" if (db_ok and redis_ok) else "degraded",
        "postgres": db_ok,
        "redis": redis_ok,
    }

    if not (db_ok and redis_ok):
        raise HTTPException(status_code=http_status.HTTP_503_SERVICE_UNAVAILABLE, detail=body)

    return body


@app.post(
    "/tenders",
    response_model=TenderOut,
    status_code=http_status.HTTP_201_CREATED,
    tags=["tenders"],
)
def create_tender(
    payload: TenderCreate,
    session: Session = SessionDep,
    publisher: EventPublisher = PublisherDep,
) -> TenderOut:
    """201, а не 200: создан новый ресурс, и клиенту это надо отличать."""
    tender = service.create_tender(
        session,
        title=payload.title,
        customer=payload.customer,
        amount=payload.amount,
        created_by=payload.created_by,
        reason=payload.reason,
        publisher=publisher,
    )
    return TenderOut.model_validate(tender)


@app.get("/tenders", response_model=list[TenderOut], tags=["tenders"])
def list_tenders(
    session: Session = SessionDep,
    tender_status: TenderStatus | None = Query(default=None, alias="status"),
    # le=200 — верхняя граница. Без неё клиент может запросить limit=1000000
    # и положить и базу, и себя. Значение по умолчанию оставляет выдачу
    # ограниченной, даже если клиент про limit не знает.
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[TenderOut]:
    tenders = service.list_tenders(session, status=tender_status, limit=limit, offset=offset)
    return [TenderOut.model_validate(t) for t in tenders]


@app.get(
    "/tenders/{tender_id}",
    response_model=TenderOut,
    responses={404: {"model": ErrorOut}},
    tags=["tenders"],
)
def get_tender(tender_id: int, session: Session = SessionDep) -> TenderOut:
    try:
        tender = service.get_tender(session, tender_id)
    except service.TenderNotFound as exc:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return TenderOut.model_validate(tender)


@app.patch(
    "/tenders/{tender_id}/status",
    response_model=TenderOut,
    responses={404: {"model": ErrorOut}, 409: {"model": ErrorOut}},
    tags=["tenders"],
)
def update_status(
    tender_id: int,
    payload: StatusUpdate,
    session: Session = SessionDep,
    publisher: EventPublisher = PublisherDep,
) -> TenderOut:
    """PATCH, потому что меняется одно поле, а не ресурс целиком.

    Про коды ошибок:
    404 — тендера нет.
    409 Conflict — тендер есть, тело запроса корректно, но переход запрещён
    текущим состоянием. Это именно конфликт с состоянием ресурса, а не ошибка
    разбора запроса, поэтому не 422 и не 400. Клиент по коду понимает,
    что повтор того же запроса не поможет, пока состояние не изменится.
    """
    try:
        tender = service.change_status(
            session,
            tender_id=tender_id,
            target=payload.status,
            changed_by=payload.changed_by,
            reason=payload.reason,
            publisher=publisher,
        )
    except service.TenderNotFound as exc:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except TransitionError as exc:
        raise HTTPException(status_code=http_status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    return TenderOut.model_validate(tender)


@app.get(
    "/tenders/{tender_id}/history",
    response_model=list[StatusChangeOut],
    responses={404: {"model": ErrorOut}},
    tags=["tenders"],
)
def get_history(tender_id: int, session: Session = SessionDep) -> list[StatusChangeOut]:
    try:
        changes = service.get_history(session, tender_id)
    except service.TenderNotFound as exc:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return [StatusChangeOut.model_validate(c) for c in changes]


@app.get("/events", tags=["service"])
def recent_events(
    publisher: EventPublisher = PublisherDep,
    count: int = Query(default=20, ge=1, le=100),
) -> list[dict]:
    """Последние события из ленты Redis.

    Эндпоинт нужен, чтобы работу третьего контейнера можно было проверить
    curl-ом, не подключаясь к Redis клиентом.
    """
    return publisher.read_recent(count=count)
