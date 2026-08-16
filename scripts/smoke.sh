#!/bin/sh
# Сквозная проверка работающего сервиса по HTTP.
#
# Скрипт один, а вызывают его две разные стадии пайплайна:
#   - стадия docker  — проверяет образ, собранный из исходников;
#   - стадия deploy  — проверяет образ, скачанный из реестра.
#
# Почему вынесено в файл, а не написано дважды в ci.yml: две копии проверки
# расходятся на второй правке, и тогда стадии проверяют разное, продолжая
# называться одинаково.
#
# Использование: ./scripts/smoke.sh http://localhost:8000

set -e

BASE_URL="${1:-http://localhost:8000}"

fail() {
    echo "ПРОВАЛ: $1" >&2
    exit 1
}

echo "[smoke] Цель: $BASE_URL"

# --- 1. Живость вместе с зависимостями -------------------------------------
# Мало получить код 200: /health отвечает 200 и в состоянии, когда одна из
# зависимостей отвалилась. Проверяются обе явно.
health=$(curl --fail --silent "$BASE_URL/health") || fail "/health недоступен"
echo "[smoke] /health -> $health"

echo "$health" | grep -q '"postgres":true' || fail "PostgreSQL недоступен"
echo "$health" | grep -q '"redis":true' || fail "Redis недоступен"

# --- 2. Создание тендера ---------------------------------------------------
tender_id=$(curl --fail --silent -X POST "$BASE_URL/tenders" \
    -H 'Content-Type: application/json' \
    -d '{"title":"Поставка оборудования","customer":"ГУП Электросвязь","amount":"1500000.00","created_by":"smoke","reason":"Проверка развёртывания"}' \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])') \
    || fail "не удалось создать тендер"

echo "[smoke] Создан тендер $tender_id"

# --- 3. Разрешённый переход ------------------------------------------------
curl --fail --silent -X PATCH "$BASE_URL/tenders/$tender_id/status" \
    -H 'Content-Type: application/json' \
    -d '{"status":"active","changed_by":"smoke","reason":"Заявка подана"}' > /dev/null \
    || fail "переход draft -> active отклонён, хотя разрешён"

echo "[smoke] Переход draft -> active выполнен"

# --- 4. Запрещённый переход ------------------------------------------------
# Флага --fail здесь нет намеренно: ошибка — ожидаемый результат, а не сбой.
# Проверяется именно код 409, а не "любая ошибка": 500 из-за упавшего
# приложения тоже был бы ошибкой, но означал бы прямо противоположное.
code=$(curl --silent --output /dev/null --write-out '%{http_code}' \
    -X PATCH "$BASE_URL/tenders/$tender_id/status" \
    -H 'Content-Type: application/json' \
    -d '{"status":"draft","changed_by":"smoke","reason":"Откат назад"}')

[ "$code" = "409" ] || fail "на запрещённый переход ожидался 409, получен $code"

echo "[smoke] Запрещённый переход отклонён кодом 409"

# --- 5. Журнал -------------------------------------------------------------
# Две записи: создание и переход в active. Отклонённая попытка следов
# оставить не должна — это проверка того, что откат транзакции работает.
history_len=$(curl --fail --silent "$BASE_URL/tenders/$tender_id/history" \
    | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))') \
    || fail "журнал недоступен"

[ "$history_len" = "2" ] || fail "в журнале ожидалось 2 записи, получено $history_len"

echo "[smoke] В журнале ровно 2 записи, отклонённый переход следов не оставил"
echo "[smoke] Все проверки пройдены"
