"""Тесты HTTP-слоя.

Проверяются коды ответов и формат тела. Бизнес-правила уже покрыты в
test_service.py, поэтому здесь важно не повторить их ещё раз, а убедиться,
что нарушение правила превращается в правильный код ответа.
"""


def _create(client, **overrides) -> dict:
    payload = {
        "title": "Поставка серверного оборудования",
        "customer": "ГУП Электросвязь",
        "amount": "1500000.00",
        "created_by": "izzatullo",
        "reason": "Заведён из реестра госзакупок",
    }
    payload.update(overrides)
    response = client.post("/tenders", json=payload)
    return response


def test_create_returns_201_and_draft_status(client):
    response = _create(client)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "draft"
    assert body["amount"] == "1500000.00"


def test_empty_title_is_rejected_with_422(client):
    """Пустая строка проходит проверку типа str, но не проверку min_length.

    Без min_length такой тендер попал бы в базу и обнаружился бы только
    при чтении.
    """
    response = _create(client, title="")
    assert response.status_code == 422, response.text


def test_negative_amount_is_rejected_with_422(client):
    """422, а не 500.

    В базе стоит CheckConstraint, но он ответил бы ошибкой сервера.
    Клиенту нужна ошибка с указанием конкретного поля.
    """
    response = _create(client, amount="-1")
    assert response.status_code == 422, response.text


def test_status_change_returns_new_state(client):
    tender_id = _create(client).json()["id"]

    response = client.patch(
        f"/tenders/{tender_id}/status",
        json={"status": "active", "changed_by": "manager", "reason": "Заявка подана"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "active"


def test_forbidden_transition_returns_409(client):
    """409 Conflict, а не 400 и не 422.

    Тело запроса корректно, ресурс существует — не совпадает состояние.
    По коду 409 клиент понимает, что повторять тот же запрос бессмысленно,
    пока состояние не изменится.
    """
    tender_id = _create(client).json()["id"]

    response = client.patch(
        f"/tenders/{tender_id}/status",
        json={"status": "won", "changed_by": "manager", "reason": "Через голову active"},
    )

    assert response.status_code == 409, response.text
    assert "запрещён" in response.json()["detail"]


def test_reason_is_required(client):
    """Причина обязательна и не имеет значения по умолчанию.

    Журнал без причины отвечает на вопрос "что случилось", но не на вопрос
    "почему", ради которого его и читают.
    """
    tender_id = _create(client).json()["id"]

    response = client.patch(
        f"/tenders/{tender_id}/status",
        json={"status": "active", "changed_by": "manager"},
    )

    assert response.status_code == 422, response.text


def test_reason_is_optional_on_creation(client):
    """При создании причина необязательна — и это решение, а не недосмотр.

    Асимметрия со сменой статуса намеренная: событие создания объясняет себя
    само, а причина смены статуса — единственное место, где остаётся ответ
    на вопрос "почему".

    Тест закрепляет обе половины: запрос без reason проходит, и в журнале
    оказывается осмысленный текст по умолчанию, а не пустая строка.
    """
    payload = {
        "title": "Поставка серверного оборудования",
        "customer": "ГУП Электросвязь",
        "amount": "1500000.00",
        "created_by": "izzatullo",
    }

    response = client.post("/tenders", json=payload)
    assert response.status_code == 201, response.text

    history = client.get(f"/tenders/{response.json()['id']}/history").json()
    assert history[0]["reason"] == "Создание тендера"


def test_unknown_tender_returns_404(client):
    assert client.get("/tenders/999999").status_code == 404
    assert client.get("/tenders/999999/history").status_code == 404

    response = client.patch(
        "/tenders/999999/status",
        json={"status": "active", "changed_by": "manager", "reason": "Нет такого"},
    )
    assert response.status_code == 404


def test_history_endpoint_returns_full_chain(client):
    tender_id = _create(client).json()["id"]

    client.patch(
        f"/tenders/{tender_id}/status",
        json={"status": "active", "changed_by": "manager", "reason": "Заявка подана"},
    )
    client.patch(
        f"/tenders/{tender_id}/status",
        json={"status": "won", "changed_by": "director", "reason": "Контракт подписан"},
    )

    history = client.get(f"/tenders/{tender_id}/history").json()

    assert [h["to_status"] for h in history] == ["draft", "active", "won"]
    assert [h["changed_by"] for h in history] == ["izzatullo", "manager", "director"]
    assert history[2]["from_status"] == "active"


def test_list_filters_by_status(client):
    first = _create(client, title="Первый").json()["id"]
    _create(client, title="Второй")

    client.patch(
        f"/tenders/{first}/status",
        json={"status": "active", "changed_by": "manager", "reason": "Заявка подана"},
    )

    active = client.get("/tenders", params={"status": "active"}).json()

    assert [t["id"] for t in active] == [first]


def test_list_limit_is_capped(client):
    """Верхняя граница limit защищает базу от запроса на миллион строк."""
    assert client.get("/tenders", params={"limit": 1000}).status_code == 422
    assert client.get("/tenders", params={"limit": 200}).status_code == 200


def test_health_checks_real_dependencies(client):
    """Health-check обязан ходить в базу и Redis, а не отвечать "ok" всегда.

    Иначе контейнер считается здоровым при недоступной базе, и балансировщик
    продолжает слать на него трафик.
    """
    body = client.get("/health").json()

    assert body["status"] == "ok"
    assert body["postgres"] is True
    assert body["redis"] is True


def test_openapi_is_served(client):
    """Документация должна открываться — по ней проверяющий смотрит контракт."""
    assert client.get("/openapi.json").status_code == 200
