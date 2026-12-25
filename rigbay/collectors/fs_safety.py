"""Safe filesystem inspection and read-only cleanup command helpers."""

from __future__ import annotations

import glob
import os
import shlex
import stat
import tempfile
import threading
from pathlib import Path

from ..platform_os import IS_MACOS, IS_WINDOWS

SKIP_ROOT_DIRS = {"/proc", "/sys", "/dev", "/run", "/tmp"}

_UNSAFE_RM_TARGETS = frozenset({
    "/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/opt", "/proc", "/root",
    "/run", "/sbin", "/sys", "/tmp", "/usr", "/var", "/var/tmp",
    "/applications", "/library", "/system", "/users",
    "/private", "/private/etc", "/private/tmp", "/private/var", "/private/var/tmp",
})


def _strip_trailing_sep(path: str | Path) -> str:
    """Strip trailing path separators without stripping filesystem root ('/' or 'C:\\')."""
    s = str(path)
    if IS_WINDOWS:
        stripped = s.rstrip("\\/")
        if len(stripped) == 2 and stripped[1] == ":":
            return stripped + "\\"
        return stripped or s
    stripped = s.rstrip("/")
    return stripped or ("/" if s.startswith("/") else s)


def _is_link_or_reparse(path: str | Path) -> bool:
    """Return True if path is a symlink or Windows NTFS junction/reparse point."""
    try:
        lst = os.lstat(_strip_trailing_sep(path))
    except OSError:
        return False
    if stat.S_ISLNK(lst.st_mode):
        return True
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    return bool(getattr(lst, "st_file_attributes", 0) & reparse_flag)


def _is_owned_by_current_user(path: str | Path) -> bool:
    """On POSIX, verify path is owned by the current uid; always True on Windows."""
    if not hasattr(os, "getuid"):
        return True
    try:
        return os.lstat(_strip_trailing_sep(path)).st_uid == os.getuid()
    except OSError:
        return False


def _has_intermediate_link_under_root(raw_path: str | Path, allowed_roots: list[Path]) -> bool:
    """Reject symlinks/junctions anywhere from an allow-listed root down to the target."""
    cur = Path(_strip_trailing_sep(os.path.abspath(str(raw_path))))
    for _ in range(64):
        try:
            cur_real = Path(os.path.realpath(str(cur)))
        except OSError:
            return True
        if any(cur_real == r for r in allowed_roots):
            return False
        if _is_link_or_reparse(cur):
            return True
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return False


def _allowed_cache_roots() -> list[Path]:
    """Return resolved allow-listed parent directories for safe read-only cleanup commands."""
    home = Path.home()
    candidates: list[str | Path] = [tempfile.gettempdir()]
    if IS_WINDOWS:
        local_app = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
        temp_env = os.environ.get("TEMP") or os.environ.get("TMP") or str(local_app / "Temp")
        candidates.extend([
            temp_env,
            local_app / "Temp",
            local_app / "NVIDIA",
            local_app / "UnrealEngine",
            local_app / "pip",
            local_app / "uv",
            home / ".nuke",
        ])
    else:
        candidates.extend([
            "/tmp",
            "/var/tmp",
            home / ".cache",
            home / ".nuke",
            home / ".config" / "Epic",
            home / ".local" / "share" / "Trash",
            home / ".npm",
        ])
        if IS_MACOS:
            candidates.append(home / "Library" / "Caches")

    roots: list[Path] = []
    seen: set[str] = set()
    for c in candidates:
        try:
            rp = Path(os.path.realpath(os.path.expanduser(str(c))))
        except OSError:
            continue
        key = str(rp).lower() if IS_WINDOWS else str(rp)
        if key not in seen:
            seen.add(key)
            roots.append(rp)
    return roots


def safe_glob_dirs(root: str | Path, pattern: str) -> list[str]:
    """Glob subdirectories directly under root, rejecting symlinks, foreign owners, and escapes."""
    root_s = os.path.expanduser(str(root))
    if not root_s or not os.path.isdir(root_s):
        return []
    try:
        root_real = Path(os.path.realpath(root_s))
    except OSError:
        return []

    hits: list[str] = []
    for hit in sorted(glob.glob(os.path.join(root_s, pattern))):
        if _is_link_or_reparse(hit):
            continue
        try:
            lst = os.lstat(hit)
            hit_real = Path(os.path.realpath(hit))
        except OSError:
            continue
        if not stat.S_ISDIR(lst.st_mode):
            continue
        if hasattr(os, "getuid") and lst.st_uid != os.getuid():
            continue
        if hit_real == root_real or not hit_real.is_relative_to(root_real):
            continue
        hits.append(str(hit_real))
    return hits


def _win_rm_command(
    real: str,
    real_p: Path,
    home_real: str,
    roots: list[Path],
    contents_only: bool,
) -> str | None:
    norm = real.rstrip("\\/").lower()
    home_norm = home_real.rstrip("\\/").lower()
    win_sys = os.environ.get("SystemRoot", r"C:\Windows").rstrip("\\/").lower()
    forbidden_suffix = (":\\users", ":\\program files", ":\\program files (x86)")
    if not norm or len(real_p.parts) < 3 or norm in (home_norm, win_sys) or norm.endswith(forbidden_suffix):
        return None
    win_temp_norm = os.path.realpath(os.environ.get("TEMP") or tempfile.gettempdir()).rstrip("\\/").lower()
    in_allowed = any(
        (real_p != r and real_p.is_relative_to(r))
        or (contents_only and norm == win_temp_norm and real_p == r)
        for r in roots
    )
    if not in_allowed:
        return None
    ps_escaped = real.replace("'", "''")
    if contents_only:
        return f"Get-ChildItem -LiteralPath '{ps_escaped}' -Force | Remove-Item -Recurse -Force"
    return f"Remove-Item -LiteralPath '{ps_escaped}' -Recurse -Force"


def _posix_rm_command(
    real: str,
    real_p: Path,
    home_real: str,
    roots: list[Path],
    contents_only: bool,
) -> str | None:
    real_posix = real.rstrip("/") or "/"
    home_posix = home_real.rstrip("/")
    if real_posix.lower() in _UNSAFE_RM_TARGETS or real_posix == home_posix or len(Path(real_posix).parts) < 3:
        return None
    if not any(real_p != r and real_p.is_relative_to(r) for r in roots):
        return None
    quoted = shlex.quote(real_posix)
    return f"rm -rf {quoted}/*" if contents_only else f"rm -rf {quoted}"


def safe_rm_command(
    path: str | Path,
    contents_only: bool = True,
    allowed_roots: list[Path] | None = None,
) -> str | None:
    """Build a safe read-only cleanup command allow-listed to known cache/temp roots."""
    raw_in = str(path)
    if "\x00" in raw_in or "\n" in raw_in or "\r" in raw_in:
        return None
    raw = _strip_trailing_sep(os.path.expanduser(raw_in).strip())
    if not raw:
        return None
    if os.path.lexists(raw) and (_is_link_or_reparse(raw) or not _is_owned_by_current_user(raw)):
        return None

    real = os.path.realpath(raw)
    real_p = Path(real)
    home_real = os.path.realpath(str(Path.home()))
    roots = allowed_roots if allowed_roots is not None else _allowed_cache_roots()
    if _has_intermediate_link_under_root(raw, roots):
        return None
    if IS_WINDOWS:
        return _win_rm_command(real, real_p, home_real, roots, contents_only)
    return _posix_rm_command(real, real_p, home_real, roots, contents_only)


def _entry_size_bytes(
    entry: os.DirEntry[str],
    root_dev: int | None,
    seen_inodes: set[tuple[int, int]],
) -> tuple[int, bool]:
    """Return (bytes, is_dir) for a single DirEntry without following symlinks."""
    try:
        st = entry.stat(follow_symlinks=False)
    except OSError:
        return 0, False
    if root_dev and st.st_dev and st.st_dev != root_dev:
        return 0, False
    if entry.is_dir(follow_symlinks=False):
        return 0, True
    if st.st_nlink > 1 and st.st_ino:
        key = (st.st_dev, st.st_ino)
        if key in seen_inodes:
            return 0, False
        seen_inodes.add(key)
    blocks = getattr(st, "st_blocks", 0)
    return (blocks * 512 if blocks > 0 else st.st_size), False


def _iter_scandir_entries(
    it,
    stack: list[str],
    cancel: threading.Event,
    root_dev: int | None,
    seen_inodes: set[tuple[int, int]],
    visited: int,
    max_entries: int,
) -> tuple[int, int, bool, bool]:
    added = 0
    for entry in it:
        if visited >= max_entries:
            return added, visited, True, False
        visited += 1
        if visited & 2047 == 0 and cancel.is_set():
            return added, visited, False, True
        sz, is_dir = _entry_size_bytes(entry, root_dev, seen_inodes)
        if is_dir:
            stack.append(entry.path)
        else:
            added += sz
    return added, visited, False, False


def _scan_dir_one(
    cur: str,
    stack: list[str],
    cancel: threading.Event,
    root_dev: int | None,
    seen_inodes: set[tuple[int, int]],
    visited: int,
    max_entries: int,
) -> tuple[int, int, bool, bool]:
    """Scan one directory; return (bytes_added, new_visited, truncated, cancelled)."""
    try:
        with os.scandir(cur) as it:
            return _iter_scandir_entries(it, stack, cancel, root_dev, seen_inodes, visited, max_entries)
    except OSError:
        return 0, visited, False, False


def _dir_size_fast(
    root_path: str,
    cancel: threading.Event,
    root_dev: int | None = None,
    max_entries: int = 250_000,
    skip_root_dirs: set[str] | None = None,
) -> tuple[int, bool]:
    """Iterative same-filesystem directory size calculation with cancellation and truncation flag."""
    total = 0
    seen_inodes: set[tuple[int, int]] = set()
    stack = [root_path]
    visited = 0
    skip_dirs = SKIP_ROOT_DIRS if skip_root_dirs is None else skip_root_dirs

    while stack and not cancel.is_set():
        if visited >= max_entries:
            return total, True
        cur = stack.pop()
        if cur != root_path and cur in skip_dirs:
            continue
        added, visited, trunc, aborted = _scan_dir_one(
            cur, stack, cancel, root_dev, seen_inodes, visited, max_entries
        )
        total += added
        if trunc or aborted:
            return total, trunc
    return total, False
