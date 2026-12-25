"""PyInstaller entrypoint wrapper for standalone portable builds (avoids relative-import issues)."""

from __future__ import annotations

import os
import traceback


def _run() -> int:
    from rigbay.__main__ import main

    return main()


if __name__ == "__main__":
    headless = os.environ.get("QT_QPA_PLATFORM", "").lower() in ("offscreen", "minimal")
    try:
        raise SystemExit(_run())
    except SystemExit:
        raise
    except BaseException as exc:
        err_log = os.environ.get("RIGBAY_ERROR_LOG", "").strip()
        if err_log:
            try:
                with open(err_log, "w", encoding="utf-8") as fh:
                    traceback.print_exc(file=fh)
            except OSError:
                pass
        if headless:
            traceback.print_exc()
            raise SystemExit(1) from exc
        raise
