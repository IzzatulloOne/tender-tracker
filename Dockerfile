# Двухстадийная сборка.
#
# Стадия builder ставит зависимости в отдельное виртуальное окружение,
# runtime забирает только готовое окружение и код. Ожидание: в финальный
# образ не попадут ни pip со своим кэшем, ни следы сборки.

FROM python:3.12-slim AS builder

# PYTHONDONTWRITEBYTECODE=1 — не создавать .pyc в образе. Они будут созданы
# заново при первом импорте, а в слое образа занимают место впустую.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Отдельное окружение в /opt/venv, чтобы на второй стадии его можно было
# скопировать одной командой COPY, не разбираясь, что именно pip положил
# в системные каталоги.
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# requirements.txt копируется до кода приложения намеренно.
# Docker кэширует слои по содержимому: пока файл зависимостей не менялся,
# слой с pip install берётся из кэша. Если копировать всё сразу, то правка
# одной строки в app/main.py заставляла бы переустанавливать все пакеты.
COPY requirements.txt .
RUN pip install --timeout 120 --retries 8 -r requirements.txt


FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    # PYTHONUNBUFFERED=1 — логи уходят в stdout сразу, а не копятся в буфере.
    # Без него `docker logs` при падении контейнера показывает пустоту:
    # буфер не успел сброситься. Это ровно тот момент, когда логи и нужны.
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

COPY --from=builder /opt/venv /opt/venv

# Пользователь без прав root.
# По умолчанию процесс в контейнере идёт от root, и любая уязвимость
# в приложении даёт root внутри контейнера — а с ним заметно больше
# возможностей для выхода наружу. Приложению права root не нужны:
# оно только слушает порт 8000, а порты выше 1024 доступны всем.
RUN useradd --create-home --shell /bin/bash --uid 1000 app

WORKDIR /app

# Владелец файлов — пользователь app, иначе процесс не сможет читать код,
# скопированный от root.
COPY --chown=app:app alembic.ini ./
COPY --chown=app:app alembic ./alembic
COPY --chown=app:app app ./app
COPY --chown=app:app entrypoint.sh ./

RUN chmod +x entrypoint.sh

USER app

EXPOSE 8000

# ENTRYPOINT, а не CMD: скрипт должен выполняться всегда, а команду запуска
# можно переопределить через compose (например, чтобы прогнать тесты).
ENTRYPOINT ["./entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
