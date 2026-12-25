"""Allow ``python -m streamwise.live`` to invoke the unified live CLI."""

from __future__ import annotations

from streamwise.live.launcher import main

if __name__ == "__main__":
    raise SystemExit(main())
