"""A loop over a model nobody edited it for is judged by what the model declares now."""

from __future__ import annotations

import pytest

from .test_update_moved_bars import _Repo, _shown

_DJANGO = (
    "from django.db import models\n\n\nclass Owner(models.Model):\n"
    "    name = models.CharField(max_length=20)\n\n\n"
    "class Ticket(models.Model):\n    owner = {}\n"
)
_ALCHEMY = (
    "from sqlalchemy import Column, ForeignKey, Integer\n"
    "from sqlalchemy.orm import declarative_base, relationship\n\nBase = declarative_base()\n\n\n"
    "class Owner(Base):\n    __tablename__ = 'owners'\n    id = Column(Integer, primary_key=True)\n\n\n"
    "class Ticket(Base):\n    __tablename__ = 'tickets'\n    id = Column(Integer, primary_key=True)\n"
    "    owner_id = Column(ForeignKey('owners.id'))\n    owner = relationship('Owner', lazy='{}')\n"
)


@pytest.mark.parametrize(
    ("models", "lazy", "plain", "rows"),
    [
        (
            _DJANGO,
            "models.ForeignKey(Owner, on_delete=models.CASCADE)",
            "models.IntegerField()",
            "Ticket.objects.all()",
        ),
        (_ALCHEMY, "select", "joined", "db.query(Ticket).all()"),
    ],
    ids=["django", "sqlalchemy"],
)
def test_a_reader_follows_the_model(tmp_path, monkeypatch, models, lazy, plain, rows) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(
        {
            "crm/__init__.py": "",
            "crm/models.py": models.format(lazy),
            "crm/tickets.py": (
                "from crm.models import Ticket\n\n\ndef owners(db):\n    names = []\n"
                f"    for ticket in {rows}:\n        names.append(ticket.owner.name)\n    return names\n"
            ),
        }
    )
    found = ("lazy_load_in_loop", "crm/tickets.py")
    repo.init()

    for relation, stands in ((plain, False), (lazy, True)):
        different, findings = repo.follow({"crm/models.py": models.format(relation)})
        assert (found in findings) is stands
        assert not different, _shown(different)
