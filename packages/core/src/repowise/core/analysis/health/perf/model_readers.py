"""Files whose loops an edit to a model moves, in files the edit does not touch.

A loop over a model's rows is judged by the model's relations, its manager and the size
of its table, all declared elsewhere. An update therefore compares the models as the last
index read them with the models now, and names the files that spell one that moved.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from repowise.core.pyparse import parse_python
from repowise.core.workspace.sqlalchemy_models import MAY_DECLARE_RE

from ..source_reader import SourceReader
from .lazy_load import _ITER_HINTS
from .orm_models import _MANAGER_HINTS, _RELATION_HINTS, ModelIndex, build_model_index
from .table_scale import table_scales


def files_of_moved_models(
    parsed_files: Iterable[Any],
    changes: Iterable[tuple[str | None, str | None]],
    read_source: SourceReader,
    read_old: Callable[[list[str]], Mapping[str, bytes] | None],
    *,
    unsure: Collection[str] = (),
) -> set[str]:
    """Python files that read a model whose relations, manager or table size *changes*
    (each file's path before and after) moved.

    *read_old* gives the text of the paths before. Without it, or when an *unsure* path of
    models may have been read in another version, every file that loops over rows counts.

    Ceiling: a name another module than an ``__init__`` passes on is not followed when it
    turns to another model of the same name.
    """
    parsed = [pf for pf in parsed_files if pf.file_info.language == "python"]
    # Each side on its own: a rename into Python is an addition, one out of it a deletion.
    pairs = [
        (old, new) for old, new in ((_python(old), _python(new)) for old, new in changes) if old or new
    ]
    if not pairs:
        return set()
    olds = [old for old, _ in pairs if old]
    before = read_old(olds) if olds else {}
    sides = _sides(parsed, pairs, before or {}, read_source)
    models: set[str] | None = None
    if before is None or any(side.old in unsure and side.declares() for side in sides):
        tables = set(table_scales(build_model_index(parsed, read_source)).scale)
    else:
        models, tables = _moved(parsed, sides, read_source)
    return set(_readers(parsed, read_source, models, tables)) - {side.new for side in sides}


def _python(path: str | None) -> str | None:
    return path if path and path.endswith((".py", ".pyi")) else None


@dataclass(frozen=True)
class _Sides:
    """A changed file before and after: its paths and texts."""

    old: str | None
    new: str | None
    was: bytes | None
    now: bytes | None

    def declares(self) -> bool:
        return _may_declare(self.was) or _may_declare(self.now)

    def same_models(self) -> bool:
        if self.declares():
            return _declared(self.was) == _declared(self.now)
        # A class that declares nothing itself still says what a model inherits.
        old, new = _bases(self.was), _bases(self.now)
        return all(old[name] == new[name] for name in old.keys() & new.keys())


def _sides(
    parsed: list[Any],
    pairs: list[tuple[str | None, str | None]],
    before: Mapping[str, bytes],
    read_source: SourceReader,
) -> list[_Sides]:
    at = {pf.file_info.path: pf.file_info.abs_path for pf in parsed}
    after = {new: read_source(at[new]) for _, new in pairs if new in at}
    return [_Sides(old, new, before.get(old or ""), after.get(new or "")) for old, new in pairs]


def _moved(
    parsed: list[Any], sides: list[_Sides], read_source: SourceReader
) -> tuple[set[str], set[str]]:
    """The models and the tables that moved between the two sides, by name."""
    # Names a package imports from another place than before.
    passed_on = {
        name
        for side in sides
        if (side.old or side.new or "").endswith("__init__.py")
        for _, name in _imports(side.was) ^ _imports(side.now)
    }
    if not passed_on and all(side.same_models() for side in sides):
        return set(), set()
    changed = {side.new for side in sides}
    before = {side.old: side.was for side in sides if side.old and side.was is not None}
    untouched = [pf for pf in parsed if pf.file_info.path not in changed]
    was = build_model_index([*map(_old_file, before), *untouched], _reader(before, read_source))
    now = build_model_index(parsed, read_source)
    models, tables = _moved_names(was, now)
    return models | (passed_on & _relations(now).keys()), tables


def _tree(source: bytes | None) -> ast.Module | None:
    try:
        return parse_python((source or b"").decode("utf-8", "replace"))
    except (SyntaxError, ValueError, RecursionError):
        return None


def _bases(source: bytes | None) -> dict[str, list[str]]:
    tree = _tree(source) if source and b"class " in source else None
    return {
        node.name: [ast.dump(base) for base in node.bases]
        for node in (ast.walk(tree) if tree else ())
        if isinstance(node, ast.ClassDef)
    }


def _imports(source: bytes | None) -> set[tuple[str, str]]:
    """Each name a module imports, with where from."""
    tree = _tree(source)
    return {
        (f"{node.level}{node.module}.{alias.name}", alias.asname or alias.name)
        for node in (tree.body if tree else ())
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }


def _declared(source: bytes | None) -> str | None:
    """What a file says of its models, without the code that runs. Text that does not
    parse equals only itself."""
    if source is None:
        return None
    tree = _tree(source)
    if tree is None:
        return source.decode("utf-8", "replace")
    # ``get_queryset`` says what a manager loads, a decorated method may declare a column.
    says = {
        id(node)
        for cls in ast.walk(tree)
        if isinstance(cls, ast.ClassDef)
        for node in cls.body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and (node.name == "get_queryset" or node.decorator_list)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and id(node) not in says:
            # A model made in a function is a model all the same.
            node.body = [inner for inner in ast.walk(node) if isinstance(inner, ast.ClassDef)]
    return ast.dump(tree)


def _may_declare(source: bytes | None) -> bool:
    return source is not None and (
        any(hint in source for hint in (*_RELATION_HINTS, *_MANAGER_HINTS))
        or bool(MAY_DECLARE_RE.search(source.decode("utf-8", "replace")))
    )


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
        # A loop over a model without a relation has nothing to load, whatever its manager.
        relations = index.relations.get(name)
        if relations:
            found.setdefault(name, []).append((relations, name in index.custom_managers))
    for key, model in sorted(index.sqlalchemy.by_key.items()) if index.sqlalchemy else ():
        if model.mapped:
            found.setdefault(model.name, []).append((key, index.sqlalchemy_relations(key)))
    return {name: tuple(says) for name, says in found.items()}


def _moved_names(was: ModelIndex, now: ModelIndex) -> tuple[set[str], set[str]]:
    """The models with other relations, and the tables of another size."""
    old, new = _relations(was), _relations(now)
    models = {name for name in old.keys() | new.keys() if old.get(name) != new.get(name)}
    sizes, wide = table_scales(was).scale, table_scales(now).scale
    absent = object()
    tables = {
        name
        for name in sizes.keys() | wide.keys()
        if sizes.get(name, absent) != wide.get(name, absent)
    }
    return models, tables


def _readers(
    parsed: list[Any], read_source: SourceReader, models: set[str] | None, tables: set[str]
) -> Iterator[str]:
    """The files that loop over rows of *models* (``None``: of any), or spell a table."""
    spells_model = re.compile(b"") if models is None else _spells(models)
    spells_table = _spells(tables, re.IGNORECASE)
    for pf in parsed if models is None or models or tables else ():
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
