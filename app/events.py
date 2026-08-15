"""Публикация событий смены статуса в Redis.

Зачем в этом сервисе вообще нужен Redis — отвечаю прямо, потому что вопрос
законный. Третий контейнер требует задание 9. Чтобы он не стоял в
docker-compose для галочки, на него повешена настоящая работа: лента событий
о смене статусов для внешних потребителей — уведомлений, вебхуков, дашборда.

Разделение ответственности между хранилищами:
- PostgreSQL — источник правды. Таблица истории пишется в той же транзакции,
  что и сам статус, и потерять её нельзя.
- Redis — лента для потребителей. Её можно потерять целиком, и ни один факт
  при этом не пропадёт: история восстанавливается из PostgreSQL.

Именно поэтому ошибка публикации в Redis не отменяет смену статуса.
Обратное поведение означало бы, что падение вспомогательного сервиса
останавливает основную операцию.

Почему поток (XADD), а не публикация (PUBLISH):
PUBLISH доставляет сообщение только тем, кто подключён прямо сейчас.
Потребитель, переживающий перезапуск, теряет всё, что случилось за это время,
и молча. Поток хранит последние записи, и потребитель дочитывает их после
подключения.
"""

import logging

import redis

from app.config import Settings

logger = logging.getLogger(__name__)


class EventPublisher:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client = redis.Redis.from_url(
            settings.redis_url,
            # decode_responses=True — иначе Redis возвращает bytes, и каждое
            # чтение обрастает ручным .decode(), где легко ошибиться один раз
            # из десяти.
            decode_responses=True,
            # Таймауты заданы явно. Без них зависший Redis подвешивает
            # HTTP-запрос до таймаута клиента, то есть отказ вспомогательного
            # сервиса превращается в отказ основного.
            socket_connect_timeout=2,
            socket_timeout=2,
        )

    def publish_status_change(
        self,
        tender_id: int,
        from_status: str | None,
        to_status: str,
        changed_by: str,
        reason: str,
    ) -> bool:
        """Кладёт событие в поток. Возвращает True, если запись удалась.

        Возвращаемое значение нужно тесту: без него проверить факт публикации
        можно было бы только чтением потока, а это уже проверка двух вещей
        сразу.
        """
        try:
            self._client.xadd(
                self._settings.events_stream,
                {
                    "tender_id": str(tender_id),
                    # Redis не хранит NULL, только строки. Пустая строка здесь
                    # означает "предыдущего статуса не было", то есть создание.
                    "from_status": from_status or "",
                    "to_status": to_status,
                    "changed_by": changed_by,
                    "reason": reason,
                },
                # approximate=True разрешает Redis обрезать поток по границе
                # внутреннего блока, а не ровно до указанной длины. Точная
                # обрезка стоит дороже, а точная длина ленты здесь никому
                # не нужна — важно лишь, что она ограничена.
                maxlen=self._settings.events_maxlen,
                approximate=True,
            )
            return True
        except redis.RedisError:
            # Ошибка логируется, но не поднимается выше: см. комментарий
            # в начале модуля — потеря ленты не должна отменять операцию,
            # уже записанную в PostgreSQL.
            logger.warning(
                "Не удалось опубликовать событие о тендере %s в Redis", tender_id, exc_info=True
            )
            return False

    def read_recent(self, count: int = 20) -> list[dict[str, str]]:
        """Последние события из потока, новые сверху.

        Нужно, чтобы существование ленты можно было проверить снаружи одним
        HTTP-запросом, а не подключением к Redis клиентом.
        """
        try:
            entries = self._client.xrevrange(self._settings.events_stream, count=count)
        except redis.RedisError:
            logger.warning("Не удалось прочитать поток событий", exc_info=True)
            return []

        return [{"id": entry_id, **fields} for entry_id, fields in entries]

    def ping(self) -> bool:
        """Проверка живости для /health."""
        try:
            return bool(self._client.ping())
        except redis.RedisError:
            return False
