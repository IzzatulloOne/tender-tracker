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
    reason: str = Field(default="Создание тендера", min_length=1, max_length=1000)


class StatusUpdate(BaseModel):
    status: TenderStatus
    changed_by: str = Field(min_length=1, max_length=150)

    # Причина обязательна и не имеет значения по умолчанию. Значение по
    # умолчанию превратило бы журнал в набор одинаковых строк, то есть в шум.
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
