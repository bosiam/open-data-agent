"""Unified entrypoint for custom repo/VCS checks under scripts/checks/.

CI calls this script as Step 4 (alongside independent ruff / mypy / pytest steps).
Local usage:
    uv run python scripts/checks/run_all.py          # run all scripts/checks/check_*.py
    uv run python scripts/checks/run_all.py --full   # run ruff -> mypy -> pytest -> checks
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

CHECKS_DIR = Path(__file__).resolve().parent
REPO_ROOT = CHECKS_DIR.parents[1]


def _discover_check_scripts() -> list[Path]:
    return sorted(CHECKS_DIR.glob("check_*.py"))


def _run_step(label: str, cmd: list[str], *, in_ci: bool) -> int:
    if in_ci:
        print(f"::group::{label}", flush=True)
    else:
        print(f"\n=== {label} ===", flush=True)
    proc = subprocess.run(cmd, cwd=REPO_ROOT, check=False)  # noqa: S603
    if in_ci:
        print("::endgroup::", flush=True)
    return proc.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run custom repo checks under scripts/checks/.")
    parser.add_argument(
        "--full",
        action="store_true",
        help="Also run ruff, mypy, and pytest before custom scripts/checks/check_*.py",
    )
    args = parser.parse_args(argv)

    in_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    steps: list[tuple[str, list[str]]] = []
    if args.full:
        steps.extend(
            [
                ("ruff check .", [sys.executable, "-m", "ruff", "check", "."]),
                (
                    "mypy packages",
                    [sys.executable, "-m", "mypy", "--config-file", "pyproject.toml", "packages"],
                ),
                ("pytest -q", [sys.executable, "-m", "pytest", "-q"]),
            ]
        )
    for script in _discover_check_scripts():
        rel = script.relative_to(REPO_ROOT).as_posix()
        steps.append((rel, [sys.executable, str(script)]))

    failed: list[str] = []
    for idx, (label, cmd) in enumerate(steps, start=1):
        rc = _run_step(f"[{idx}/{len(steps)}] {label}", cmd, in_ci=in_ci)
        if rc != 0:
            failed.append(f"{label} (exit={rc})")

    if failed:
        print("\n[FAIL] Failed checks:\n- " + "\n- ".join(failed), file=sys.stderr)
        return 1
    print(f"\n[OK] All {len(steps)} check step(s) passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
