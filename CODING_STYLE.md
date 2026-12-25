# Rigbay Coding Style & Engineering Standards

Rigbay follows a Linux-kernel-inspired **KISS** (Keep It Simple, Stupid) engineering standard: shallow control flow, small focused functions, flat modules, explicit failure handling, and zero hidden runtime surprises.

---

## 1. Structural Hard Limits (`rigbay/` production code)

All functions and methods under `rigbay/` are statically enforced by `scripts/check_quality.py`:

| Metric | Hard Limit | Target | Notes |
|---|---|---|---|
| **Visual nesting depth** | `<= 3` | `<= 2` | `elif` shares depth with `if`; `else:` adds `+1`; nested `def`/`class` resets to `0` |
| **Cyclomatic complexity** | `<= 15` | `<= 10` | McCabe branches per function/method |
| **Function length** | `<= 60` lines | `<= 50` lines | Measured `end_lineno - lineno + 1` |

When a function approaches any limit, split out cohesive private helpers rather than compressing lines or sacrificing readability.

---

## 2. Control Flow & Dispatch

- **Use guard clauses and early returns** to keep the happy path at nesting depth `0` or `1`:
  ```python
  def parse_item(raw: str | None) -> int | None:
      if not raw:
          return None
      text = raw.strip()
      if not text.isdigit():
          return None
      return int(text)
  ```
- **Prefer flat `dict[str, Callable]` dispatch tables** over multi-branch `if/elif` chains (especially for design themes, frame painters, and command routing).
- **Keep module hierarchy flat**: avoid deep sub-package nesting and avoid circular imports (for example, shared filesystem safety helpers live in `rigbay/collectors/fs_safety.py`).

---

## 3. Error Handling & Logging

- **Zero bare `except:`**, **zero `except BaseException:`** (unless unconditionally re-raising), and **zero broad `except Exception:`** blocks in `rigbay/` production code.
- **Catch explicit, narrow exception types** such as `(OSError, ValueError)`, `(TypeError, KeyError)`, `psutil.Error`, `subprocess.SubprocessError`, or `urllib.error.URLError`.
- **Never fail open** on security, process-kill, or filesystem-safety boundaries.
- **Log unexpected/diagnostic failures** with `logging.getLogger(__name__).debug(...)` or `.warning(...)` instead of silently swallowing errors.

---

## 4. Runtime, GUI & Cross-Platform Discipline

- **Conky-light non-blocking GUI thread**: Never run blocking subprocesses, `psutil.disk_usage()`, or network probes on the Qt main thread. Push heavy or slow I/O to bounded background workers and wakeable sleeps (`threading.Event`).
- **Bound timers and retire threads cleanly**: Pass explicit `QObject` context to `QTimer.singleShot(...)` and stop/join or detach background threads via `_retire_qthread` on shutdown/tab switch.
- **Wayland / X11 / Windows / macOS safety**:
  - Centralize OS detection and XDG path resolution in `rigbay/platform_os.py`.
  - Never call `libX11` unless `rigbay.x11_effects._x11_active()` is `True`.
  - Never hardcode workstation-specific hardware models, paths, or directories (`990 PRO`, `Blackwell Max-Q`, `/var/lib/llm-stack`, `houdini20.5`, `repos`).
- **Zero idle QSS/repaint churn**: Cache stylesheets (`set_style_cached`) and only schedule animation repaints for designs/widgets that actively animate.
- **Preserve compatibility**: Keep Python `3.10+` and PyQt6 `6.4+` compatibility, and keep backwards-compatible re-exports on split UI modules (`rigbay/ui/main_window.py`, `rigbay/ui/modules.py`, `rigbay/ui/widgets.py`).

---

## 5. Running the Quality Gate

Run the unified zero-dependency quality gate from the repository root before every commit:

```bash
# Full gate: AST structural checks, syntax/hygiene, flake8, optional ruff/mypy/shellcheck, and unittest
python3 scripts/check_quality.py

# Fast static-only check (skips unittest)
python3 scripts/check_quality.py --skip-tests

# Full gate + release packaging check (verifies CHANGELOG, .deb, and wheel contents)
python3 scripts/check_quality.py --release
```

Supporting linter configurations live in `.flake8` and `pyproject.toml` (`[tool.ruff]` and `[tool.mypy]`).
