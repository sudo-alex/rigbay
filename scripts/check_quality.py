#!/usr/bin/env python3
"""Zero-dependency structural, static-analysis, and test quality gate for Rigbay."""

from __future__ import annotations

import argparse
import ast
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
RIGBAY_DIR = ROOT_DIR / "rigbay"
TESTS_DIR = ROOT_DIR / "tests"
SCRIPTS_DIR = ROOT_DIR / "scripts"

MAX_FUNC_LINES = 60
MAX_NESTING_DEPTH = 3
MAX_COMPLEXITY = 15

BANNED_SUBSTRINGS = (
    "990 PRO",
    "Blackwell Max-Q",
    "/var/lib/llm-stack",
    "houdini20.5",
)
REPOS_PATH_RE = re.compile(r'(?:~/repos\b|/\s*["\']repos["\'])')
SHELL_TARGETS = (
    "install.sh",
    "bin/rigbay",
    "bin/rigbay-verify",
    "scripts/build_deb.sh",
)


@dataclass(frozen=True)
class FuncMetrics:
    name: str
    lineno: int
    lines: int
    depth: int
    complexity: int


def _iter_py_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.rglob("*.py") if "__pycache__" not in p.parts)


def _block_depth(stmts: list[ast.stmt], depth: int) -> int:
    best = depth
    for stmt in stmts:
        best = max(best, _stmt_depth(stmt, depth))
    return best


def _if_depth(stmt: ast.If, depth: int) -> int:
    best = max(depth + 1, _block_depth(stmt.body, depth + 1))
    if len(stmt.orelse) == 1 and isinstance(stmt.orelse[0], ast.If):
        return max(best, _stmt_depth(stmt.orelse[0], depth))
    if stmt.orelse:
        return max(best, depth + 1, _block_depth(stmt.orelse, depth + 1))
    return best


def _loop_depth(stmt: ast.For | ast.AsyncFor | ast.While, depth: int) -> int:
    best = max(depth + 1, _block_depth(stmt.body, depth + 1))
    if stmt.orelse:
        best = max(best, depth + 1, _block_depth(stmt.orelse, depth + 1))
    return best


def _with_depth(stmt: ast.With | ast.AsyncWith, depth: int) -> int:
    return max(depth + 1, _block_depth(stmt.body, depth + 1))


def _try_depth(stmt: ast.Try, depth: int) -> int:
    best = max(depth + 1, _block_depth(stmt.body, depth + 1))
    for handler in stmt.handlers:
        best = max(best, depth + 1, _block_depth(handler.body, depth + 1))
    if stmt.orelse:
        best = max(best, depth + 1, _block_depth(stmt.orelse, depth + 1))
    if stmt.finalbody:
        best = max(best, depth + 1, _block_depth(stmt.finalbody, depth + 1))
    return best


def _match_depth(stmt: ast.Match, depth: int) -> int:
    best = depth + 1
    for case in stmt.cases:
        best = max(best, _block_depth(case.body, depth + 1))
    return best


_DEPTH_HANDLERS: dict[type[ast.stmt], Callable[[ast.stmt, int], int]] = {
    ast.If: _if_depth,  # type: ignore[dict-item]
    ast.For: _loop_depth,  # type: ignore[dict-item]
    ast.AsyncFor: _loop_depth,  # type: ignore[dict-item]
    ast.While: _loop_depth,  # type: ignore[dict-item]
    ast.With: _with_depth,  # type: ignore[dict-item]
    ast.AsyncWith: _with_depth,  # type: ignore[dict-item]
    ast.Try: _try_depth,  # type: ignore[dict-item]
    ast.Match: _match_depth,  # type: ignore[dict-item]
}
if hasattr(ast, "TryStar"):
    _DEPTH_HANDLERS[ast.TryStar] = _try_depth  # type: ignore[dict-item]


def _stmt_depth(stmt: ast.stmt, depth: int) -> int:
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return depth
    handler = _DEPTH_HANDLERS.get(type(stmt))
    if handler is None:
        return depth
    return handler(stmt, depth)


def _is_wildcard_case(node: ast.match_case) -> bool:
    pat = node.pattern
    return (
        isinstance(pat, ast.MatchAs)
        and pat.pattern is None
        and pat.name is None
        and node.guard is None
    )


def _node_complexity(node: ast.AST) -> int:
    if isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.IfExp)):
        return 1
    if isinstance(node, ast.match_case):
        return 0 if _is_wildcard_case(node) else 1
    if isinstance(node, ast.comprehension):
        return len(node.ifs)
    if isinstance(node, ast.BoolOp):
        return max(0, len(node.values) - 1)
    return 0


def _cyclomatic_complexity(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    cc = 1
    stack: list[ast.AST] = list(fn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        cc += _node_complexity(node)
        stack.extend(ast.iter_child_nodes(node))
    return cc


def _collect_func_metrics(tree: ast.Module) -> list[FuncMetrics]:
    metrics: list[FuncMetrics] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        end_line = node.end_lineno or node.lineno
        metrics.append(
            FuncMetrics(
                name=node.name,
                lineno=node.lineno,
                lines=end_line - node.lineno + 1,
                depth=_block_depth(node.body, 0),
                complexity=_cyclomatic_complexity(node),
            )
        )
    return metrics


def _except_names(type_node: ast.expr | None) -> set[str]:
    if isinstance(type_node, ast.Name):
        return {type_node.id}
    if isinstance(type_node, ast.Tuple):
        return {elt.id for elt in type_node.elts if isinstance(elt, ast.Name)}
    return set()


def _unconditionally_reraises(handler: ast.ExceptHandler) -> bool:
    if not handler.body or not isinstance(handler.body[-1], ast.Raise):
        return False
    stack: list[ast.AST] = list(handler.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.Return):
            return False
        stack.extend(ast.iter_child_nodes(node))
    return True


def _check_excepts(path: Path, tree: ast.Module, *, allow_broad: bool) -> list[str]:
    rel = path.relative_to(ROOT_DIR)
    errors: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        if node.type is None:
            errors.append(f"{rel}:{node.lineno}: bare 'except:' is forbidden")
            continue
        if allow_broad:
            continue
        names = _except_names(node.type)
        if "BaseException" in names and not _unconditionally_reraises(node):
            errors.append(f"{rel}:{node.lineno}: 'except BaseException:' must unconditionally re-raise")
        if "Exception" in names:
            errors.append(f"{rel}:{node.lineno}: broad 'except Exception:' is forbidden in rigbay/")
    return errors


def _check_hardcodes(path: Path, source: str, tree: ast.Module) -> list[str]:
    rel = path.relative_to(ROOT_DIR)
    errors: list[str] = []
    for banned in BANNED_SUBSTRINGS:
        if banned in source:
            errors.append(f"{rel}: contains banned workstation hardcode {banned!r}")
    if REPOS_PATH_RE.search(source):
        errors.append(f"{rel}: contains banned 'repos' path reference")
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        val = node.value
        if val == "repos" or "/repos" in val or "\\repos" in val or "~/repos" in val:
            errors.append(f"{rel}:{node.lineno}: contains banned 'repos' string literal {val!r}")
    return errors


def _check_rigbay_file(path: Path, *, check_hardcodes: bool) -> list[str]:
    rel = path.relative_to(ROOT_DIR)
    try:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
    except (OSError, SyntaxError) as exc:
        return [f"{rel}: parse failed: {exc}"]

    errors: list[str] = []
    for fm in _collect_func_metrics(tree):
        if fm.lines > MAX_FUNC_LINES:
            errors.append(f"{rel}:{fm.lineno}: {fm.name}() is {fm.lines} lines (max {MAX_FUNC_LINES})")
        if fm.depth > MAX_NESTING_DEPTH:
            errors.append(f"{rel}:{fm.lineno}: {fm.name}() nesting depth {fm.depth} (max {MAX_NESTING_DEPTH})")
        if fm.complexity > MAX_COMPLEXITY:
            errors.append(f"{rel}:{fm.lineno}: {fm.name}() complexity {fm.complexity} (max {MAX_COMPLEXITY})")
    errors.extend(_check_excepts(path, tree, allow_broad=False))
    if check_hardcodes:
        errors.extend(_check_hardcodes(path, source, tree))
    return errors


def _check_aux_file(path: Path) -> list[str]:
    rel = path.relative_to(ROOT_DIR)
    try:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
    except (OSError, SyntaxError) as exc:
        return [f"{rel}: parse failed: {exc}"]
    return _check_excepts(path, tree, allow_broad=True)


def _run_cmd(label: str, cmd: list[str], *, env: dict[str, str] | None = None) -> bool:
    print(f"[RUN] {label}: {' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=ROOT_DIR, env=env, check=False)
    if proc.returncode != 0:
        print(f"[FAIL] {label} exited with code {proc.returncode}")
        return False
    print(f"[OK] {label}")
    return True


def _tool_env(use_uvx: bool) -> dict[str, str] | None:
    if not use_uvx:
        return None
    env = dict(os.environ)
    env.setdefault("UV_TOOL_DIR", str(Path(tempfile.gettempdir()) / "rigbay-uv-tools"))
    return env


def _probe_cmd(cmd: list[str], env: dict[str, str] | None) -> bool:
    try:
        probe = subprocess.run([*cmd, "--version"], capture_output=True, text=True, env=env, check=False, timeout=15)
        return probe.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _resolve_tool(tool_name: str, *, allow_uvx: bool = False) -> tuple[list[str], dict[str, str] | None] | None:
    exe = shutil.which(tool_name)
    if exe is not None and _probe_cmd([exe], None):
        return [exe], None
    if allow_uvx:
        uvx = shutil.which("uvx")
        uv_env = _tool_env(True)
        if uvx is not None and _probe_cmd([uvx, "--offline", tool_name], uv_env):
            return [uvx, "--offline", tool_name], uv_env
    reason = "not installed" if exe is None else "broken shim"
    print(f"[SKIP] {tool_name} ({reason})")
    return None


def _run_static_checks() -> bool:
    errors: list[str] = []
    for path in _iter_py_files(RIGBAY_DIR):
        errors.extend(_check_rigbay_file(path, check_hardcodes=True))
    errors.extend(_check_rigbay_file(Path(__file__).resolve(), check_hardcodes=False))
    for path in _iter_py_files(TESTS_DIR) + _iter_py_files(SCRIPTS_DIR):
        errors.extend(_check_aux_file(path))

    if errors:
        print(f"[FAIL] AST & hygiene checks ({len(errors)} issue(s)):")
        for err in errors:
            print(f"  {err}")
        return False
    print("[OK] AST structural, exception, hardcode, and syntax checks")
    return True


def _run_linters() -> bool:
    ok = True
    flake8_cmd = _resolve_tool("flake8")
    if flake8_cmd is not None:
        cmd, env = flake8_cmd
        ok &= _run_cmd("flake8 critical", [*cmd, "--select=F,E9,W6", "rigbay", "tests", "scripts"], env=env)
        ok &= _run_cmd("flake8 configured", [*cmd, "rigbay", "tests", "scripts"], env=env)
    else:
        print("[FAIL] flake8 is required for quality gate")
        ok = False

    for name, args, allow_uvx in (
        ("ruff", ["check", "rigbay", "tests", "scripts"], True),
        ("mypy", ["rigbay"], True),
        ("shellcheck", list(SHELL_TARGETS), False),
    ):
        resolved = _resolve_tool(name, allow_uvx=allow_uvx)
        if resolved is not None:
            cmd, env = resolved
            ok &= _run_cmd(name, [*cmd, *args], env=env)
    return ok


def _expected_package_relpaths() -> set[str]:
    expected = {p.relative_to(ROOT_DIR).as_posix() for p in _iter_py_files(RIGBAY_DIR)}
    expected.add("rigbay/assets/rigbay.svg")
    return expected


def _verify_changelog_version() -> bool:
    sys.path.insert(0, str(ROOT_DIR))
    import rigbay

    changelog = (ROOT_DIR / "CHANGELOG.md").read_text(encoding="utf-8")
    if rigbay.__version__ not in changelog:
        print(f"[FAIL] CHANGELOG.md does not mention rigbay.__version__ ({rigbay.__version__})")
        return False
    print(f"[OK] release version {rigbay.__version__} present in CHANGELOG.md")
    return True


def _verify_deb_contents(expected: set[str]) -> bool:
    if shutil.which("dpkg-deb") is None:
        print("[SKIP] .deb package verification (dpkg-deb not installed)")
        return True
    with tempfile.TemporaryDirectory(prefix="rigbay-deb-") as td:
        if not _run_cmd("build_deb", ["./scripts/build_deb.sh", td]):
            return False
        debs = list(Path(td).glob("rigbay_*_all.deb"))
        if len(debs) != 1:
            print(f"[FAIL] expected 1 .deb artifact, found {len(debs)}")
            return False
        proc = subprocess.run(["dpkg-deb", "--contents", str(debs[0])], capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            print(f"[FAIL] dpkg-deb --contents failed: {proc.stderr}")
            return False
        prefix = "./usr/lib/python3/dist-packages/"
        missing = [rel for rel in sorted(expected) if f"{prefix}{rel}" not in proc.stdout]
        for extra in ("./usr/bin/rigbay", "./usr/bin/rigbay-verify", "./usr/share/applications/rigbay.desktop"):
            if extra not in proc.stdout:
                missing.append(extra)
        if missing:
            print(f"[FAIL] .deb missing {len(missing)} file(s): {missing[:5]}")
            return False
    print(f"[OK] .deb archive contains all {len(expected)} package files + desktop/bin entries")
    return True


def _verify_wheel_contents(expected: set[str]) -> bool:
    uv_exe = shutil.which("uv")
    if uv_exe is None:
        print("[SKIP] wheel verification (uv not installed)")
        return True
    egg_info = ROOT_DIR / "rigbay.egg-info"
    existed_before = egg_info.exists()
    with tempfile.TemporaryDirectory(prefix="rigbay-whl-") as td:
        proc = subprocess.run(
            [uv_exe, "build", "--offline", "--wheel", "--out-dir", td],
            cwd=ROOT_DIR,
            capture_output=True,
            text=True,
            check=False,
        )
        if not existed_before and egg_info.exists():
            shutil.rmtree(egg_info, ignore_errors=True)
        if proc.returncode != 0:
            print(f"[SKIP] offline wheel build unavailable ({proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else proc.returncode})")
            return True
        wheels = list(Path(td).glob("rigbay-*.whl"))
        if len(wheels) != 1:
            print(f"[FAIL] expected 1 wheel artifact, found {len(wheels)}")
            return False
        with zipfile.ZipFile(wheels[0]) as zf:
            names = set(zf.namelist())
        missing = sorted(expected - names)
        if missing:
            print(f"[FAIL] wheel missing {len(missing)} file(s): {missing[:5]}")
            return False
    print(f"[OK] wheel archive contains all {len(expected)} package files")
    return True


def _run_release_checks() -> bool:
    expected = _expected_package_relpaths()
    ok = _verify_changelog_version()
    ok &= _verify_deb_contents(expected)
    ok &= _verify_wheel_contents(expected)
    return ok


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Rigbay code quality gates.")
    parser.add_argument("--fast", "--skip-tests", action="store_true", dest="skip_tests", help="Skip unittest suite")
    parser.add_argument("--release", action="store_true", help="Also build and verify .deb and wheel package contents")
    args = parser.parse_args(argv)

    ok = _run_static_checks()
    ok &= _run_linters()
    if args.release:
        ok &= _run_release_checks()
    if not args.skip_tests:
        env = dict(os.environ)
        env["QT_QPA_PLATFORM"] = "offscreen"
        ok &= _run_cmd("unittest", [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"], env=env)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
