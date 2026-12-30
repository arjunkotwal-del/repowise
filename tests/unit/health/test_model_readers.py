"""Which files an edit to a model reaches (``perf/model_readers.py``)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from repowise.core.analysis.health.perf import model_readers
from repowise.core.analysis.health.perf.model_readers import files_of_moved_models

_DJANGO = (
    "from django.db import models\n\n\nclass Owner(models.Model):\n    name = models.TextField()\n\n\n"
    "class Ticket(models.Model):\n    owner = {owner}\n\n    def label(self):\n        return {label}\n"
)
_KEY = 'models.ForeignKey(Owner, on_delete=models.CASCADE, related_name="tickets")'
_ALCHEMY = (
    "from db import Base\n\n\nclass Order(Base):\n    __tablename__ = 'orders'\n"
    "    lines = relationship('Line', lazy='{lazy}')\n    {extra}\n\n\n"
    "class Line(Base):\n    __tablename__ = 'lines'\n    order_id = Column(ForeignKey('orders.id'))\n\n\n"
    "class Touched(Base):\n    __tablename__ = 'touched'\n    file_path = Column(String)\n    commit_sha = Column(String)\n"
)
_READERS = {
    "tickets.py": "def owners():\n    return [t.owner for t in Ticket.objects.all()]\n",
    "owners.py": "def tickets():\n    return [o.tickets for o in Owner.objects.all()]\n",
    "urgent.py": "def urgent():\n    return [t.owner for t in UrgentTicket.objects.all()]\n",
    "kinds.py": "from models import Ticket\n\n\nclass UrgentTicket(Ticket):\n    get_queryset = None\n",
    "orders.py": "def lines(db):\n    return [o.lines for o in db.query(Order)]\n",
    "raw.py": "def ids(db):\n    return [r for r in db.execute('SELECT id FROM orders')]\n",
    "names.py": "KIND = 'Ticket'\n",
    "app.ts": "const Ticket = db.query(Order)\n",
}


def _moved(before: dict[str, str], after: dict[str, str], old_known: bool = True) -> set[str]:
    texts = {**_READERS, **after}
    parsed = [
        SimpleNamespace(
            file_info=SimpleNamespace(
                path=path,
                abs_path=f"/repo/{path}",
                language="python" if path.endswith(".py") else "typescript",
            )
        )
        for path in texts
    ]
    paths = sorted(before.keys() | after.keys())
    return files_of_moved_models(
        parsed,
        [(p if p in before else None, p if p in after else None) for p in paths],
        lambda path: texts[path.removeprefix("/repo/")].encode(),
        lambda olds: {p: before[p].encode() for p in olds} if old_known else None,
    )


def _django(owner: str = _KEY, label: str = "1") -> dict[str, str]:
    return {"models.py": _DJANGO.format(owner=owner, label=label)}


def _alchemy(lazy: str = "select", extra: str = "note = 1") -> dict[str, str]:
    return {"models.py": _ALCHEMY.format(lazy=lazy, extra=extra)}


# The target gains or loses the accessor, and a subclass elsewhere inherits the field.
_TICKET_READERS = {"tickets.py", "owners.py", "urgent.py"}


def test_a_relation_reaches_the_readers_of_every_model_it_moves() -> None:
    plain = _django("models.IntegerField()")
    assert _moved(_django(), plain) == _TICKET_READERS
    assert _moved(plain, _django()) == _TICKET_READERS


def test_models_that_come_or_go_reach_their_readers() -> None:
    assert _moved(_django(), {}) == _TICKET_READERS
    assert _moved({}, _django()) == _TICKET_READERS


def test_a_loading_strategy_and_a_table_size_reach_their_readers() -> None:
    assert _moved(_alchemy(), _alchemy(lazy="joined")) == {"orders.py"}
    # Keyed by a file, the table and its child grow with the repository.
    assert _moved(_alchemy(), _alchemy(extra="file_path = Column(String)")) == {
        "orders.py",
        "raw.py",
    }


def test_the_file_a_model_moved_from_is_known_by_the_old_text() -> None:
    assert _moved(_django(), {"tables.py": _django()["models.py"]}) == set()


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (_django(), _django(label="2")),
        ({"util.py": "A = 1\n"}, {"util.py": "A = 2\n"}),
        ({"app.ts": "a"}, {"app.ts": "b"}),
    ],
    ids=["a-method", "no-model", "other-language"],
)
def test_an_edit_that_declares_nothing_else_reads_no_other_file(monkeypatch, before, after) -> None:
    monkeypatch.setattr(model_readers, "build_model_index", None)
    assert _moved(before, after) == set()


def test_every_model_counts_when_the_old_text_is_unknown() -> None:
    assert _moved(_django(), _django(), old_known=False) == _TICKET_READERS
