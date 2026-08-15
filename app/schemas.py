"""Схемы запросов и ответов.

Почему схемы отдельно от моделей SQLAlchemy, а не отдаём модель напрямую:
таблица и контракт API меняются по разным причинам. Если отдавать модель,
то любая новая колонка автоматически утекает наружу — так в ответах и
появляются служебные поля и хеши паролей. Здесь наружу уходит только то,
что перечислено явно.
"""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.transitions import TenderStatus


class TenderCreate(BaseModel):
    # min_length=1 нужен, потому что пустая строка проходит проверку типа str.
    # Без него в базу попадает тендер с пустым названием, и это обнаруживается
    # уже на чтении.
    title: str = Field(min_length=1, max_length=500)
    customer: str = Field(min_length=1, max_length=300)

    # ge=0 дублирует CheckConstraint в базе намеренно. База — последний
    # рубеж и отвечает ошибкой 500, а Pydantic отвечает 422 с указанием
    # конкретного поля. Пользователю нужна вторая ошибка, а не первая.
    amount: Decimal = Field(ge=0, max_digits=14, decimal_places=2)

    created_by: str = Field(min_length=1, max_length=150)

    # Здесь у причины есть значение по умолчанию, а в StatusUpdate его нет.
    # Асимметрия намеренная.
    #
    # Событие создания объясняет себя само: тендер завели, других вариантов
    # нет. Требовать текст, который во всех записях будет одинаковым, — это
    # трение без единого бита новой информации.
    # А вот при смене статуса причина несёт то, чего больше взять неоткуда:
    # почему сняли с торгов, почему проиграли. Там значение по умолчанию
    # превратило бы журнал в шум, поэтому его нет.
    reason: str = Field(default="Создание тендера", min_length=1, max_length=1000)


class StatusUpdate(BaseModel):
    status: TenderStatus
    changed_by: str = Field(min_length=1, max_length=150)

    # Причина обязательна и без значения по умолчанию — в отличие от
    # TenderCreate, где оно есть. Разбор асимметрии в комментарии там же.
    # Коротко: при смене статуса причина — единственное место, где остаётся
    # ответ на вопрос "почему", и подставлять его за пользователя нельзя.
    reason: str = Field(min_length=1, max_length=1000)


class StatusChangeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    from_status: TenderStatus | None
    to_status: TenderStatus
    changed_by: str
    reason: str
    changed_at: datetime


class TenderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    customer: str
    amount: Decimal
    status: TenderStatus
    created_at: datetime
    updated_at: datetime


class ErrorOut(BaseModel):
    """Единый формат ошибки.

    Нужен, чтобы клиент разбирал ответы одинаково независимо от того, какая
    именно проверка не прошла, и чтобы формат ошибки был виден в OpenAPI,
    а не выяснялся опытным путём.
    """

    detail: str
