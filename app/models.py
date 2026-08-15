"""Таблицы базы данных.

Две таблицы: тендер и история изменений его статуса.
"""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Numeric,
    String,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.transitions import TenderStatus


class Base(DeclarativeBase):
    pass


# Тип статуса объявлен один раз и переиспользуется в обеих таблицах.
#
# native_enum=True создаёт в PostgreSQL настоящий тип ENUM, а не строку.
# Плюс: невалидный статус нельзя записать даже руками через psql в обход
# приложения — база откажет. Проверка живёт там же, где данные.
# Минус, который надо назвать честно: добавление нового статуса потребует
# ALTER TYPE в миграции, это дороже, чем правка CHECK-констрейнта.
# Выбран ENUM, потому что статусов четыре и они заданы бизнес-процессом,
# а не растут со временем.
#
# create_type=False — тип создаётся явно в миграции. Иначе SQLAlchemy
# пытается создать его на каждой таблице и падает на второй.
status_enum = Enum(
    TenderStatus,
    name="tender_status",
    native_enum=True,
    create_type=False,
    values_callable=lambda enum_cls: [member.value for member in enum_cls],
)


class Tender(Base):
    __tablename__ = "tenders"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    customer: Mapped[str] = mapped_column(String(300), nullable=False)

    # Numeric, а не Float. Float хранит 0.1 приближённо, и на сумме контракта
    # это превращается в расхождение с документами на копейки, которое потом
    # ищут вручную. Numeric(14, 2) считает точно и вмещает до 999 млрд.
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)

    status: Mapped[TenderStatus] = mapped_column(
        status_enum, nullable=False, default=TenderStatus.DRAFT
    )

    # server_default=func.now() — время ставит база, а не приложение.
    # Если инстансов приложения несколько и их часы разошлись, порядок
    # событий в истории поедет. У базы часы одни.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    history: Mapped[list["StatusChange"]] = relationship(
        back_populates="tender",
        # cascade нужен, чтобы удаление тендера не оставляло висящие записи
        # истории. Реальное удаление в проде я бы запретил, но раз тендер
        # удалить технически можно, история не должна переживать свой объект.
        cascade="all, delete-orphan",
        order_by="StatusChange.changed_at",
    )

    __table_args__ = (
        # Сумма контракта не может быть отрицательной. Проверка в базе, а не
        # только в Pydantic: Pydantic защищает вход через API, а константа в
        # базе защищает ещё и от импорта данных скриптом мимо приложения.
        CheckConstraint("amount >= 0", name="ck_tenders_amount_non_negative"),
        # Индекс по статусу нужен под запрос "покажи все активные тендеры" —
        # это основной сценарий такого сервиса. Без него каждый такой запрос
        # читает всю таблицу.
        Index("ix_tenders_status", "status"),
    )


class StatusChange(Base):
    """История изменений статуса: кто, когда, почему.

    Почему это отдельная таблица, а не JSON-поле в tenders:
    1. Запись сюда только добавляется и никогда не меняется. Строка тендера
       при этом не переписывается целиком на каждое изменение.
    2. По индексу (tender_id, changed_at) история одного тендера достаётся
       без чтения всей таблицы. JSON-поле пришлось бы прочитать и записать
       целиком ради одной новой записи.
    3. Отдельные колонки позволяют строить аналитику SQL-запросом
       ("сколько тендеров перешло в won за месяц"), а по JSON это разбор
       строки на каждой строке таблицы.
    """

    __tablename__ = "tender_status_changes"

    id: Mapped[int] = mapped_column(primary_key=True)

    # ondelete="CASCADE" на уровне базы дублирует cascade в relationship
    # намеренно: relationship работает только когда удаление идёт через ORM,
    # а DELETE обычным SQL его не увидит. Правило целостности должно
    # действовать независимо от того, кто удаляет.
    tender_id: Mapped[int] = mapped_column(
        ForeignKey("tenders.id", ondelete="CASCADE"), nullable=False
    )

    # from_status допускает NULL — это запись о создании тендера, у которой
    # нет предыдущего состояния. Без неё в истории появилась бы дырка:
    # первое изменение выглядело бы возникшим из ниоткуда.
    from_status: Mapped[TenderStatus | None] = mapped_column(status_enum, nullable=True)
    to_status: Mapped[TenderStatus] = mapped_column(status_enum, nullable=False)

    # Кто изменил. Авторизации в этом сервисе нет — её проверяет отдельное
    # задание 8, — поэтому значение приходит явным полем запроса. В системе
    # с аутентификацией сюда пришёл бы идентификатор из токена, и полю от
    # клиента доверять было бы нельзя. Это сознательное упрощение, а не
    # недосмотр.
    changed_by: Mapped[str] = mapped_column(String(150), nullable=False)

    # Почему изменили. Поле обязательное: журнал без причины отвечает только
    # на вопрос "что случилось", а разбираются обычно с вопросом "почему".
    reason: Mapped[str] = mapped_column(String(1000), nullable=False)

    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    tender: Mapped["Tender"] = relationship(back_populates="history")

    __table_args__ = (
        # Составной индекс именно в таком порядке: сначала tender_id, потом
        # changed_at. Основной запрос — "история одного тендера по порядку".
        # Ведущая колонка отбирает нужные строки, вторая сразу даёт их
        # отсортированными, поэтому отдельная сортировка не выполняется.
        Index("ix_status_changes_tender_time", "tender_id", "changed_at"),
    )
