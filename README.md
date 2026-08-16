# Tender Tracker

Микросервис трекинга статусов тендеров с неизменяемым журналом изменений.

Тестовое задание: **№6 (микросервис трекинга статусов)** как приложение
и **№9 (Docker, docker-compose, CI/CD)** как обвязка вокруг него.

Разбор логики и алгоритма, а также обоснование всех решений — в
[SOLUTION.md](SOLUTION.md).

---

## Что делает сервис

Тендер живёт по конечному автомату:

```
draft ──▶ active ──┬──▶ won
                   └──▶ lost
```

`won` и `lost` — конечные состояния, выхода из них нет. Любой переход мимо
этой схемы отклоняется кодом `409 Conflict`.

Каждое изменение статуса пишется в отдельную таблицу: кто изменил, когда,
на что и почему. Запись статуса и запись в журнал выполняются в одной
транзакции, поэтому состояния «статус поменялся, а следа нет» не существует.

---

## Запуск

Нужен только Docker.

```bash
docker compose up -d --build --wait
```

Поднимаются три контейнера: приложение (FastAPI), PostgreSQL и Redis.
Флаг `--wait` возвращает управление после того, как все три прошли
healthcheck, а не просто стартовали.

Документация API: <http://localhost:8000/docs>

Проверка:

```bash
curl -s http://localhost:8000/health
# {"status":"ok","postgres":true,"redis":true}
```

Остановить и удалить данные:

```bash
docker compose down -v
```

---

## Эндпоинты

| Метод | Путь | Назначение |
|---|---|---|
| `POST` | `/tenders` | Создать тендер (сразу в статусе `draft`) |
| `GET` | `/tenders` | Список с фильтром `?status=` и постраничностью |
| `GET` | `/tenders/{id}` | Один тендер |
| `PATCH` | `/tenders/{id}/status` | Сменить статус |
| `GET` | `/tenders/{id}/history` | Полный журнал изменений |
| `GET` | `/events` | Последние события из ленты Redis |
| `GET` | `/health` | Живость с реальной проверкой PostgreSQL и Redis |

### Пример

```bash
# создать
curl -s -X POST http://localhost:8000/tenders \
  -H 'Content-Type: application/json' \
  -d '{
        "title": "Поставка серверного оборудования",
        "customer": "ГУП Электросвязь",
        "amount": "1500000.00",
        "created_by": "izzatullo",
        "reason": "Заведён из реестра госзакупок"
      }'

# перевести в active
curl -s -X PATCH http://localhost:8000/tenders/1/status \
  -H 'Content-Type: application/json' \
  -d '{"status": "active", "changed_by": "manager", "reason": "Заявка подана"}'

# запрещённый переход — 409
curl -s -X PATCH http://localhost:8000/tenders/1/status \
  -H 'Content-Type: application/json' \
  -d '{"status": "draft", "changed_by": "manager", "reason": "Откат назад"}'
# {"detail":"Переход 'active' -> 'draft' запрещён. Из 'active' допустимо: lost, won"}

# журнал
curl -s http://localhost:8000/tenders/1/history
```

---

## Тесты

Тесты идут против настоящих PostgreSQL и Redis, а не против SQLite и
заглушек: проверяемое поведение (`SELECT ... FOR UPDATE`, тип `ENUM`,
`ON DELETE CASCADE`, потоки Redis) в заглушках просто отсутствует.

```bash
docker compose --profile test run --rm tests
```

Команда поднимает базу и Redis, накатывает миграции и прогоняет `pytest`
в том же образе, на котором работает приложение.

Что покрыто:

- `tests/test_transitions.py` — граф переходов, без базы и HTTP;
- `tests/test_service.py` — транзакции, каскад, `ENUM` в базе, гонка
  параллельных изменений;
- `tests/test_api.py` — коды ответов и валидация;
- `tests/test_events.py` — лента Redis и поведение при её отказе.

---

## Стек

| Компонент | Выбор |
|---|---|
| API | FastAPI + Pydantic v2 |
| ORM | SQLAlchemy 2.0 (синхронный) |
| Миграции | Alembic |
| База | PostgreSQL 16 |
| Брокер / лента событий | Redis 7 |
| Тесты | pytest |
| Линтеры | flake8, black |
| CI | GitHub Actions |

---

## CI/CD

Файл [.github/workflows/ci.yml](.github/workflows/ci.yml), пять стадий:

```
      ─────────── CI ───────────      ────────── CD ──────────
lint ──┐
       ├──▶ docker ──▶ publish ──▶ deploy
tests ─┘                    (только main)
```

1. **lint** — `black --check` и `flake8` при каждом пуше в любую ветку.
2. **tests** — `pytest` против PostgreSQL и Redis, поднятых как сервисы job.
3. **docker** — `docker compose up --wait` и сквозной сценарий по HTTP:
   создание → смена статуса → отклонённый переход → журнал. Проверяется
   собранный образ, а не исходники.
4. **publish** — только для `main`: образ уходит в `ghcr.io` с тегом по SHA
   коммита и `latest`.
5. **deploy** — скачивает опубликованный образ, разворачивает через
   [docker-compose.prod.yml](docker-compose.prod.yml), прогоняет проверку и
   **откатывается на предыдущую версию, если что-то пошло не так**.
   Работоспособность отката проверяется тут же, отдельным шагом.

### Развернуть вручную

Та же команда, которой пользуется пайплайн:

```bash
IMAGE=ghcr.io/izzatulloone/tender-tracker:<sha> \
POSTGRES_PASSWORD=<пароль> \
./scripts/deploy.sh
```

Скрипт скачивает образ, поднимает три контейнера, ждёт `healthy`, накатывает
миграции, прогоняет сквозную проверку — и возвращает предыдущую версию,
если проверка провалилась.

Откат вручную — это запуск предыдущего тега, без пересборки:

```bash
IMAGE=ghcr.io/izzatulloone/tender-tracker:<предыдущий-sha> \
POSTGRES_PASSWORD=<пароль> \
./scripts/deploy.sh
```

Почему развёртывание скачивает образ, а не собирает его на месте, разобрано
в [SOLUTION.md](SOLUTION.md).

---

## Лицензия

[MIT](LICENSE)
