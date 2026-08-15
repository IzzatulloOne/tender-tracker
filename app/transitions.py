"""Разрешённые переходы между статусами тендера.

Почему это отдельный модуль без импортов SQLAlchemy и FastAPI:
здесь чистая функция от двух значений, её тест не требует ни базы, ни
поднятого приложения. Такой тест выполняется за миллисекунды и не может
упасть по причине "не поднялся PostgreSQL", то есть его падение всегда
означает ошибку в логике, а не в окружении.
"""

from enum import Enum


class TenderStatus(str, Enum):
    """Наследование от str — чтобы значение сериализовалось в JSON как
    "draft", а не как объект Enum, и чтобы сравнение с обычной строкой
    работало без ручного приведения типов.
    """

    DRAFT = "draft"
    ACTIVE = "active"
    WON = "won"
    LOST = "lost"


# Граф переходов. Ключ — текущий статус, значение — куда из него можно уйти.
#
# Почему граф описан данными, а не цепочкой if:
# добавление статуса — это правка одной строки таблицы, а не поиск всех
# ветвлений по коду. И тест может пройти по всем парам статусов циклом,
# а не перечислять случаи руками.
#
# Почему won и lost никуда не ведут: это конечные состояния. Тендер,
# который выиграли, нельзя снова сделать черновиком — такая правка означала бы
# подмену исторического факта, а история изменений в этом сервисе неизменяема.
ALLOWED_TRANSITIONS: dict[TenderStatus, frozenset[TenderStatus]] = {
    TenderStatus.DRAFT: frozenset({TenderStatus.ACTIVE}),
    TenderStatus.ACTIVE: frozenset({TenderStatus.WON, TenderStatus.LOST}),
    TenderStatus.WON: frozenset(),
    TenderStatus.LOST: frozenset(),
}


class TransitionError(ValueError):
    """Переход между статусами запрещён правилами."""


def is_allowed(current: TenderStatus, target: TenderStatus) -> bool:
    return target in ALLOWED_TRANSITIONS[current]


def check_transition(current: TenderStatus, target: TenderStatus) -> None:
    """Бросает TransitionError, если переход запрещён.

    Почему отдельно от is_allowed: вызывающему коду в сервисном слое нужно
    исключение с текстом для ответа API, а тестам и любой другой проверке
    удобнее булево значение. Разделение избавляет от try/except там, где
    нужен просто ответ "да/нет".
    """
    if current == target:
        # Повторная установка того же статуса — не ошибка данных, но и не
        # изменение. Пропускать её молча нельзя: в истории появилась бы
        # запись о переходе, которого не было.
        raise TransitionError(f"Тендер уже в статусе '{current.value}'")

    if not is_allowed(current, target):
        allowed = sorted(s.value for s in ALLOWED_TRANSITIONS[current])
        allowed_text = ", ".join(allowed) if allowed else "нет доступных переходов"
        raise TransitionError(
            f"Переход '{current.value}' -> '{target.value}' запрещён. "
            f"Из '{current.value}' допустимо: {allowed_text}"
        )
