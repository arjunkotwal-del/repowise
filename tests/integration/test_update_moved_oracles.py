"""A test nobody edited is judged again when the helper that asserts for it moves."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from repowise.core.pipeline.incremental import graph
from tests.integration.test_update_moved_bars import _Repo, _shown

_CHECK = "def check(value):\n    assert value == 1\n"
_SILENT = "def check(value):\n    return value\n"
_CHECK_TS = "export function checkOne(value: number) {\n  expect(value).toBe(1);\n}\n"
_BASE = {
    "app/__init__.py": "",
    "app/size.py": "def size(value):\n    return len(value)\n",
    "tests/__init__.py": "",
    "tests/helpers.py": _CHECK,
    # One more call on the way to the assert.
    "tests/steps.py": "from tests.helpers import check\n\n\ndef step(value):\n    check(value)\n",
    "tests/test_near.py": (
        "from app.size import size\nfrom tests.helpers import check\n\n\n"
        "def test_near():\n    check(size('a'))\n"
    ),
    "tests/test_far.py": (
        "from app.size import size\nfrom tests.steps import step\n\n\n"
        "def test_far():\n    step(size('a'))\n"
    ),
    "tests/test_silent.py": "from app.size import size\n\n\ndef test_silent():\n    size('a')\n",
    # A case here is a callback without a symbol of its own.
    "web/__tests__/helpers.ts": _CHECK_TS,
    "web/__tests__/size.test.ts": (
        "import { checkOne } from './helpers';\n\n"
        "it('has one', () => {\n  const value = 'a'.length;\n  checkOne(value);\n});\n"
    ),
}
_ALWAYS = "tests/test_silent.py"
_NEAR, _FAR, _TS = "tests/test_near.py", "tests/test_far.py", "web/__tests__/size.test.ts"


def _assertion_free(store: Path) -> set[str]:
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        rows = db.execute(
            "SELECT file_path FROM health_findings WHERE status = 'open' "
            "AND biomarker_type = 'assertion_free_test'"
        )
        return {path for (path,) in rows}


def _step(repo: _Repo, files: dict[str, str | None]) -> set[str]:
    different, _ = repo.follow(files)
    assert not different, _shown(different)
    return _assertion_free(repo.path / ".repowise")


def test_tests_follow_the_helper_that_asserts_for_them(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    assert _assertion_free(repo.init()) == {_ALWAYS}

    # The helpers stop asserting, then assert again.
    silent = {
        "tests/helpers.py": _SILENT,
        "web/__tests__/helpers.ts": _CHECK_TS.replace("expect(value).toBe(1)", "return value"),
    }
    assert _step(repo, silent) == {_ALWAYS, _NEAR, _FAR, _TS}
    assert _step(repo, {path: _BASE[path] for path in silent}) == {_ALWAYS}


def test_tests_follow_the_calls_on_the_way(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    repo.init()

    steps = "tests/steps.py"
    assert _step(repo, {steps: "def step(value):\n    return value\n"}) == {_ALWAYS, _FAR}
    assert _step(repo, {steps: _BASE[steps]}) == {_ALWAYS}
    # The graph that is left names neither the helper nor the calls to it.
    assert _step(repo, {"tests/helpers.py": None}) == {_ALWAYS, _NEAR, _FAR}


def test_every_test_is_judged_when_the_graph_cannot_be_compared(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    repo.init()
    monkeypatch.setattr(graph, "_graph_delta", lambda *_a, **_k: graph.Unknown(graph.FAILED))
    assert _step(repo, {"tests/helpers.py": _SILENT}) == {_ALWAYS, _NEAR, _FAR}
