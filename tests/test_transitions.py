"""Тесты графа переходов.

Ни базы, ни HTTP — только чистая логика. Если эти тесты красные, сломаны
именно правила, а не окружение.
"""

import itertools

import pytest

from app.transitions import (
    ALLOWED_TRANSITIONS,
    TenderStatus,
    TransitionError,
    check_transition,
    is_allowed,
)


def test_draft_goes_only_to_active():
    assert is_allowed(TenderStatus.DRAFT, TenderStatus.ACTIVE)
    assert not is_allowed(TenderStatus.DRAFT, TenderStatus.WON)
    assert not is_allowed(TenderStatus.DRAFT, TenderStatus.LOST)


def test_active_goes_to_won_and_lost():
    assert is_allowed(TenderStatus.ACTIVE, TenderStatus.WON)
    assert is_allowed(TenderStatus.ACTIVE, TenderStatus.LOST)
    assert not is_allowed(TenderStatus.ACTIVE, TenderStatus.DRAFT)


@pytest.mark.parametrize("terminal", [TenderStatus.WON, TenderStatus.LOST])
def test_terminal_statuses_have_no_exit(terminal):
    """Из выигранного и проигранного тендера выхода нет ни в один статус."""
    for target in TenderStatus:
        assert not is_allowed(terminal, target)


def test_same_status_is_rejected():
    """Повтор того же статуса — не изменение, и записи в журнале быть не должно."""
    with pytest.raises(TransitionError, match="уже в статусе"):
        check_transition(TenderStatus.ACTIVE, TenderStatus.ACTIVE)


def test_every_status_is_described_in_graph():
    """Защита от забытого статуса.

    Если в TenderStatus добавят значение и не добавят строку в
    ALLOWED_TRANSITIONS, is_allowed упадёт с KeyError в рантайме — то есть
    на проде. Этот тест ловит такое при добавлении, а не при использовании.
    """
    assert set(ALLOWED_TRANSITIONS) == set(TenderStatus)


def test_error_message_lists_available_transitions():
    """Текст ошибки должен подсказывать, что делать.

    Ошибка вида "переход запрещён" заставляет клиента лезть в исходники,
    чтобы узнать допустимые варианты.
    """
    with pytest.raises(TransitionError) as exc:
        check_transition(TenderStatus.DRAFT, TenderStatus.WON)

    assert "active" in str(exc.value)


def test_no_transition_pair_is_silently_allowed():
    """Проходим по всем парам статусов и сверяем is_allowed с check_transition.

    Цикл вместо перечисления случаев руками: при добавлении статуса тест
    автоматически покроет новые пары, а список случаев пришлось бы дописывать.
    """
    for current, target in itertools.product(TenderStatus, TenderStatus):
        if current == target:
            continue
        if is_allowed(current, target):
            check_transition(current, target)  # не должно бросать
        else:
            with pytest.raises(TransitionError):
                check_transition(current, target)
