"""PyInstaller entrypoint wrapper for standalone portable builds (avoids relative-import issues)."""

from rigbay.__main__ import main


if __name__ == "__main__":
    raise SystemExit(main())
