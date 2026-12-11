"""lens and connector-reviewer share one engine (`reviewer_core`), not two copies.

The two reviewers once held 23 same-named modules, 8,905 lines of them the
same, with no shared import: every engine fix had to be ported by hand, and
some were not (FND-5640). The engine now lives in `.github/scripts/reviewer_core`.
These tests keep it there: a module copied back into a reviewer, a function
both reviewers hold with the same code, or two reviewer modules that drift into
the same code again, fails here.

A whole-module ratio alone let about 80% of `review.py` stay copied: 54 of its
functions were byte-identical in both reviewers while the module pair scored
0.75 (FND-6149). So functions are compared one by one too.
"""

from __future__ import annotations

import ast
import difflib
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
LENS = SCRIPTS / "lens"
CONNECTOR_REVIEWER = SCRIPTS / "connector_reviewer"
CORE = SCRIPTS / "reviewer_core"

#: At or above this difflib ratio, two namesake modules are one module kept
#: twice: move the shared part to `reviewer_core` and pass in what differs.
MAX_RATIO = 0.9


def _ratio(a: Path, b: Path) -> float:
    return difflib.SequenceMatcher(
        None,
        a.read_text(encoding="utf-8").splitlines(),
        b.read_text(encoding="utf-8").splitlines(),
        autojunk=False,
    ).ratio()


#: A function this long (decorators to its last line) whose code is the same in
#: both reviewers is one function kept twice.
MIN_TWIN_LINES = 6


def _is_docstring(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def _functions(path: Path) -> dict[str, tuple[int, int, str]]:
    """Every function and method of a module, nested ones included, by dotted
    name: (first line, line count, its code). The code is the AST of its
    signature and body without the docstring, so a copy whose docstring or
    comments were reworded for the other reviewer, or whose layout differs,
    still reads as the same code."""
    out: dict[str, tuple[int, int, str]] = {}

    def walk(node: ast.AST, prefix: str) -> None:
        for n in ast.iter_child_nodes(node):
            if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef):
                start = min([d.lineno for d in n.decorator_list] + [n.lineno])
                body = n.body[1:] if _is_docstring(n.body[0]) else n.body
                code = "\n".join(
                    [
                        ast.dump(n.args),
                        ast.dump(n.returns) if n.returns else "",
                        *(ast.dump(d) for d in n.decorator_list),
                        *(ast.dump(b) for b in body),
                    ]
                )
                end = n.end_lineno or n.lineno
                out[prefix + n.name] = (start, end - start + 1, code)
                walk(n, f"{prefix}{n.name}.")
            elif isinstance(n, ast.ClassDef):
                walk(n, f"{prefix}{n.name}.")
            else:
                # A definition inside a module-level `if` or `try` (a
                # version-gated implementation) is still one of the module's.
                walk(n, prefix)

    walk(ast.parse(path.read_text(encoding="utf-8")), "")
    return out


def _twins(lens_dir: Path, cr_dir: Path) -> list[str]:
    """Each same-named function of two namesake modules whose code is the same,
    as `module:name (lens line, connector-reviewer line)`."""
    found: list[str] = []
    for name in _namesakes(lens_dir, cr_dir):
        ours, theirs = _functions(lens_dir / name), _functions(cr_dir / name)
        for fn in sorted(ours.keys() & theirs.keys()):
            (a, lines, code), (b, _, other) = ours[fn], theirs[fn]
            if code == other and lines >= MIN_TWIN_LINES:
                found.append(f"{name}:{fn} (lens:{a}, connector_reviewer:{b})")
    return found


def _namesakes(lens_dir: Path = LENS, cr_dir: Path = CONNECTOR_REVIEWER) -> list[str]:
    return sorted(
        p.name
        for p in lens_dir.glob("*.py")
        if (cr_dir / p.name).is_file() and p.name != "__init__.py"
    )


def test_the_namesakes_are_found():
    """The parametrised test below needs modules to compare; a moved directory
    would otherwise pass it vacuously."""
    assert {"review.py", "agent.py", "tools.py"} <= set(_namesakes())


@pytest.mark.parametrize("name", _namesakes())
def test_no_lens_module_is_a_copy_of_its_connector_reviewer_namesake(name: str):
    ratio = _ratio(LENS / name, CONNECTOR_REVIEWER / name)
    assert ratio < MAX_RATIO, (
        f"lens/{name} and connector_reviewer/{name} are {ratio:.2f} similar: "
        "move what they share to reviewer_core and pass in what differs "
        "(.github/connector-reviewer/FORK.md)"
    )


def test_no_function_is_kept_in_both_reviewers():
    """A function both reviewers hold with the same code belongs in
    `reviewer_core`, with what differs passed in (an `Identity`, a policy, a
    callable): kept twice, a fix to one copy leaves the other behind."""
    twins = _twins(LENS, CONNECTOR_REVIEWER)
    assert not twins, (
        "move each to reviewer_core and pass in what differs "
        "(.github/connector-reviewer/FORK.md):\n  " + "\n  ".join(twins)
    )


def test_the_function_pairing_sees_a_copy(tmp_path: Path):
    """The check above compares the functions it finds; this proves it finds
    them. A copied function is a twin whatever its docstring, comments or
    layout, nested, method and `if`/`try`-gated ones included; a short one, or one whose code
    differs, is not."""
    lens_dir, cr_dir = tmp_path / "lens", tmp_path / "connector_reviewer"
    lens_dir.mkdir()
    cr_dir.mkdir()
    body = """
    total = 0
    for x in xs:
        if x > 0:
            total += x
    return total
"""
    (lens_dir / "m.py").write_text(
        f'''
def summed(xs: list[int]) -> int:
    """lens's sum."""{body}

class C:
    def method(self, xs: list[int]) -> int:{body.replace(chr(10) + "    ", chr(10) + "        ")}

def short(x):
    return x

def differs(xs):
    return sorted(xs)[0] + 1 + len(xs) + max(xs) + min(xs)

if True:
    def gated(xs: list[int]) -> int:{body.replace(chr(10) + "    ", chr(10) + "        ")}
'''
    )
    (cr_dir / "m.py").write_text(
        f'''
def summed(xs: list[int]) -> int:
    # connector-reviewer's sum, reworded and laid out differently.
    """The sum of the positive values."""{body.replace("total = 0", "total = (0)")}

class C:
    def method(self, xs: list[int]) -> int:{body.replace(chr(10) + "    ", chr(10) + "        ")}

def short(x):
    return x

def differs(xs):
    return sorted(xs)[0] + 2 + len(xs) + max(xs) + min(xs)

try:
    def gated(xs: list[int]) -> int:{body.replace(chr(10) + "    ", chr(10) + "        ")}
except ImportError:
    pass
'''
    )
    assert [t.split(" ")[0] for t in _twins(lens_dir, cr_dir)] == [
        "m.py:C.method",
        "m.py:gated",
        "m.py:summed",
    ]


def test_the_function_pairing_reads_the_real_reviewers():
    """The two reviewers still share function names to compare: a moved
    directory would otherwise pass the twin check vacuously."""
    shared = sum(
        len(
            _functions(LENS / name).keys()
            & _functions(CONNECTOR_REVIEWER / name).keys()
        )
        for name in _namesakes()
    )
    assert shared >= 50, shared


def test_no_reviewer_keeps_a_module_the_engine_holds():
    """A module of `reviewer_core` copied back into a reviewer would be a fork
    of the engine again, even before it drifts."""
    engine = {p.name for p in CORE.glob("*.py")} - {"__init__.py"}
    for reviewer in (LENS, CONNECTOR_REVIEWER):
        kept = engine & {p.name for p in reviewer.glob("*.py")}
        # `identity.py` is each reviewer's own value of `reviewer_core.identity`.
        assert kept <= {"identity.py"}, (reviewer.name, sorted(kept))


def test_the_engine_names_no_reviewer():
    """Nothing in `reviewer_core` imports a reviewer: what differs is passed in
    (an `Identity`, a `Layout`, an `Approach`), so both reviewers' tests can
    run in one process."""
    for src in CORE.glob("*.py"):
        text = src.read_text(encoding="utf-8")
        for reviewer in ("lens", "connector_reviewer"):
            assert f"from {reviewer}" not in text, (src.name, reviewer)
            assert f"import {reviewer}" not in text, (src.name, reviewer)
