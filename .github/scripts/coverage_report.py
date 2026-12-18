#!/usr/bin/env python3
"""Combine the backend coverage data files, print a summary and enforce the floor.

Usage: coverage_report.py <data-dir> [<floor-file>]

<data-dir> holds the `.coverage.*` files written by the API process and by the
pytest run (see docker-compose.coverage.yml). The floor file holds one number,
the lowest total coverage a change may leave behind. When coverage is higher the
report says so, so the floor can be raised and the gain kept.

Writes coverage.json, coverage.xml, htmlcov/ and summary.md next to the data.
"""
import json
import os
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"


def run(*args, **kw):
    return subprocess.run(args, check=True, **kw)


def main():
    data_dir = Path(sys.argv[1]).resolve()
    floor_file = Path(sys.argv[2]) if len(sys.argv) > 2 else BACKEND / "coverage-floor.txt"
    floor = float(floor_file.read_text().split()[0])
    if not list(data_dir.glob(".coverage.*")) and not (data_dir / ".coverage").exists():
        sys.exit(f"coverage_report: no coverage data files in {data_dir}")

    env = {**os.environ, "COVERAGE_FILE": str(data_dir / ".coverage")}
    # The path map in .coveragerc sends /app/... and /app/backend/... to backend/.
    rc = BACKEND / ".coveragerc"
    os.chdir(REPO)
    run(sys.executable, "-m", "coverage", "combine", "--keep", f"--rcfile={rc}", str(data_dir), env=env)
    json_path = data_dir / "coverage.json"
    run(sys.executable, "-m", "coverage", "json", f"--rcfile={rc}", "-o", str(json_path), env=env)
    run(sys.executable, "-m", "coverage", "xml", f"--rcfile={rc}", "-o", str(data_dir / "coverage.xml"), env=env)
    run(sys.executable, "-m", "coverage", "html", f"--rcfile={rc}", "-d", str(data_dir / "htmlcov"), env=env)

    data = json.loads(json_path.read_text())
    total = data["totals"]["percent_covered"]
    folders = defaultdict(lambda: [0, 0])
    for name, info in data["files"].items():
        rel = Path(name)
        for base in (BACKEND, Path("backend")):
            try:
                rel = rel.relative_to(base)
                break
            except ValueError:
                pass
        top = rel.parts[0] if len(rel.parts) > 1 else "(top level)"
        s = info["summary"]
        folders[top][0] += s["covered_lines"]
        folders[top][1] += s["num_statements"]

    lines = [
        "### Backend coverage",
        "",
        f"**{total:.1f}%** of {data['totals']['num_statements']:,} statements "
        f"({data['totals']['missing_lines']:,} not run). Floor: {floor:g}%.",
        "",
        "| Folder | Covered | Statements | Coverage |",
        "| --- | ---: | ---: | ---: |",
    ]
    for top, (cov, tot) in sorted(folders.items()):
        lines.append(f"| {top} | {cov:,} | {tot:,} | {100 * cov / tot:.1f}% |")
    if total >= floor + 1:
        lines += ["", f"Coverage is {total - floor:.1f} points above the floor. "
                      f"Raise `backend/coverage-floor.txt` to {int(total)} to keep the gain."]
    summary = "\n".join(lines) + "\n"
    (data_dir / "summary.md").write_text(summary)
    print(summary)
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a") as fh:
            fh.write(summary)

    if total + 1e-9 < floor:
        sys.exit(f"Backend coverage {total:.2f}% is below the floor of {floor:g}%.")


if __name__ == "__main__":
    main()
