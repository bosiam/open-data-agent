"""Commit hygiene gate: enforces Why: rationale (with audited gate-skip) and slice-size warnings."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys

DEFAULT_MAX_CORE_LINES = 400


def evaluate_commit_hygiene(
    message: str,
    core_changed_lines: int,
    *,
    max_core_lines: int = DEFAULT_MAX_CORE_LINES,
) -> tuple[bool, list[str], list[str]]:
    """Evaluate a commit message and core-code churn against repo hygiene rules."""
    errors: list[str] = []
    warnings: list[str] = []
    lower = message.lower()

    has_skip = "gate-skip:" in lower
    has_why = "why:" in lower

    if has_skip:
        warnings.append("AUDITED_BYPASS: commit declared explicit `gate-skip:` reason.")
    elif not has_why:
        errors.append(
            "MISSING_WHY: Commit message must include a `Why:` explanation "
            "(or explicit `gate-skip: <reason>` for audited hotfix bypass)."
        )

    if core_changed_lines > max_core_lines:
        warnings.append(
            f"LARGE_CORE_SLICE: {core_changed_lines} lines changed under packages/ "
            f"(recommended <= {max_core_lines} for regular feature commits)."
        )

    return len(errors) == 0, errors, warnings


def _run_git(args: list[str]) -> str:
    git_bin = shutil.which("git") or "git"
    proc = subprocess.run(  # noqa: S603
        [git_bin, *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout


def _count_core_changed_lines(rev: str) -> int:
    raw = _run_git(["show", "--numstat", "--format=", rev])
    total = 0
    for line in raw.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        added, deleted, path = parts
        if not path.startswith("packages/"):
            continue
        if added.isdigit():
            total += int(added)
        if deleted.isdigit():
            total += int(deleted)
    return total


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check commit Why: rationale and slice size.")
    parser.add_argument("--rev", default="HEAD", help="Git revision to inspect (default: HEAD)")
    parser.add_argument(
        "--max-core-lines",
        type=int,
        default=DEFAULT_MAX_CORE_LINES,
        help="Warning threshold for lines changed under packages/ (default: 400)",
    )
    args = parser.parse_args(argv)

    message = _run_git(["log", "-1", "--pretty=%B", args.rev])
    core_lines = _count_core_changed_lines(args.rev)
    ok, errors, warnings = evaluate_commit_hygiene(
        message, core_lines, max_core_lines=args.max_core_lines
    )

    for warn in warnings:
        print(f"[WARN] {warn}")
    for err in errors:
        print(f"[FAIL] {err}", file=sys.stderr)
    if ok:
        print(f"[OK] Commit hygiene passed for {args.rev} (packages/ churn: {core_lines} lines).")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
