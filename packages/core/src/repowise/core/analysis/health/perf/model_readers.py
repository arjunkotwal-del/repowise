"""Files whose loops an edit to a model moves, in files the edit does not touch.

A loop over a model's rows is judged by the model's relations, its manager and the size
of its table, all declared elsewhere. An update therefore compares the models as the last
index read them with the models now, and names the files that spell one that moved.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from types import SimpleNamespace
from typing import Any

from repowise.core.pyparse import parse_python
from repowise.core.workspace.sqlalchemy_models import DECLARES_RE

from ..source_reader import SourceReader
from .lazy_load import _ITER_HINTS
from .orm_models import _MANAGER_HINTS, _RELATION_HINTS, ModelIndex, build_model_index
from .table_scale import table_scales

# What a mixin or an abstract base declares without a table of its own.
_MEMBER_HINTS = (b"relationship(", b"Column(", b"mapped_column(", b"Mapped[")


def files_of_moved_models(
    parsed_files: Iterable[Any],
    changes: Iterable[tuple[str | None, str | None]],
    read_source: SourceReader,
    read_old: Callable[[list[str]], Mapping[str, bytes] | None],
) -> set[str]:
    """Python files that read a model whose relations, manager or table size *changes*
    (each file's path before and after) moved. *read_old* gives the text of the paths before;
    without it every model counts as moved."""
    parsed = [pf for pf in parsed_files if pf.file_info.language == "python"]
    now = {pf.file_info.path: pf for pf in parsed}
    pairs = [(o, n) for o, n in changes if (o or n or "").endswith(".py")]
    if not pairs:
        return set()
    olds = [old for old, _ in pairs if old]
    before = read_old(olds) if olds else {}
    after = {n: read_source(now[n].file_info.abs_path) for _, n in pairs if n in now}
    if before is None:
        moved = _moved_names(None, build_model_index(parsed, read_source))
    else:
        same = all(_declared(before.get(o or "")) == _declared(after.get(n or "")) for o, n in pairs)
        if same:
            return set()
        untouched = [pf for path, pf in now.items() if path not in after]
        gone = [_old_file(path) for path in before]
        moved = _moved_names(
            build_model_index([*gone, *untouched], _reader(before, read_source)),
            build_model_index(parsed, read_source),
        )
    return set(_readers(parsed, read_source, *moved)) - after.keys()


def _declared(source: bytes | None) -> str | None:
    """What a file that may declare a model says of it, without its methods; ``None`` when
    it declares none. Unparsable text equals nothing but itself."""
    if source is None or not _may_declare(source):
        return None
    text = source.decode("utf-8", "replace")
    try:
        tree = parse_python(text)
        for node in ast.walk(tree):
            # ``get_queryset`` says what a manager loads, a decorated one may declare a column.
            if (
                isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
                and node.name != "get_queryset"
                and not node.decorator_list
            ):
                node.body = []
        return ast.dump(tree)
    except (SyntaxError, ValueError, RecursionError):
        return text


def _may_declare(source: bytes) -> bool:
    return any(
        hint in source for hint in (*_RELATION_HINTS, *_MANAGER_HINTS, *_MEMBER_HINTS)
    ) or bool(DECLARES_RE.search(source.decode("utf-8", "replace")))


_OLD = "before::"


def _old_file(path: str) -> Any:
    info = SimpleNamespace(path=path, abs_path=_OLD + path, language="python")
    return SimpleNamespace(file_info=info)


def _reader(before: Mapping[str, bytes], read_source: SourceReader) -> SourceReader:
    def read(abs_path: str) -> bytes | None:
        if abs_path.startswith(_OLD):
            return before.get(abs_path.removeprefix(_OLD))
        return read_source(abs_path)

    return read


def _relations(index: ModelIndex) -> dict[str, tuple]:
    """By model name, all that a loop over its rows is judged by."""
    found: dict[str, list] = {}
    for name in index.models:
        relations = index.relations.get(name)
        if relations:
            found.setdefault(name, []).append((relations, name in index.custom_managers))
    for key, model in sorted(index.sqlalchemy.by_key.items()) if index.sqlalchemy else ():
        if model.mapped:
            found.setdefault(model.name, []).append((key, index.sqlalchemy_relations(key)))
    return {name: tuple(says) for name, says in found.items()}


def _moved_names(was: ModelIndex | None, now: ModelIndex) -> tuple[set[str], set[str]]:
    """The models with other relations, and the tables of another size."""
    old, new = _relations(was) if was else {}, _relations(now)
    models = {name for name in old.keys() | new.keys() if old.get(name) != new.get(name)}
    sizes, wide = table_scales(was).scale if was else {}, table_scales(now).scale
    absent = object()
    tables = {
        name
        for name in sizes.keys() | wide.keys()
        if sizes.get(name, absent) != wide.get(name, absent)
    }
    return models, tables


def _readers(
    parsed: list[Any], read_source: SourceReader, models: set[str], tables: set[str]
) -> Iterator[str]:
    spells_model, spells_table = _spells(models), _spells(tables, re.IGNORECASE)
    for pf in parsed if models or tables else ():
        source = read_source(pf.file_info.abs_path)
        if source is not None and (
            (spells_model.search(source) and any(hint in source for hint in _ITER_HINTS))
            or spells_table.search(source)
        ):
            yield pf.file_info.path


def _spells(names: set[str], flags: int = 0) -> re.Pattern[bytes]:
    any_of = "|".join(sorted(map(re.escape, names)))
    # ``$.`` matches nothing: no name is spelled.
    return re.compile(rf"\b(?:{any_of})\b".encode() if names else rb"$.", flags)
