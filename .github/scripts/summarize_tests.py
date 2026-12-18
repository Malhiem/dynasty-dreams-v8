"""Writes a pass/fail summary of a JUnit XML or Jest JSON file to the job summary page.

Usage: summarize_tests.py "<title>" <path>   (appends Markdown to $GITHUB_STEP_SUMMARY, or prints it)
"""
import json
import os
import sys
import xml.etree.ElementTree as ET

LIST_LIMIT = 40


def junit(path):
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    total = failed = skipped = 0
    failures = []
    for case in (c for s in suites for c in s.iter("testcase")):
        total += 1
        name = f"{case.get('classname', '')}::{case.get('name', '')}".strip(":")
        if case.find("failure") is not None or case.find("error") is not None:
            failed += 1
            failures.append(name)
        elif case.find("skipped") is not None:
            skipped += 1
    return total, failed, skipped, failures


def jest(path):
    data = json.load(open(path))
    failures = [
        f"{r['name'].split('/src/')[-1]}::{t['fullName']}"
        for r in data["testResults"] for t in r["assertionResults"] if t["status"] == "failed"
    ]
    return data["numTotalTests"], data["numFailedTests"], data["numPendingTests"], failures


def main():
    title, path = sys.argv[1], sys.argv[2]
    lines = [f"### {title}", ""]
    if not os.path.exists(path):
        lines.append(f"No results file at `{path}` — the job stopped before the tests wrote one.")
    else:
        total, failed, skipped, failures = (jest if path.endswith(".json") else junit)(path)
        lines.append(f"**{total - failed - skipped} passed, {failed} failed, {skipped} skipped** ({total} tests)")
        if failures:
            lines += ["", "Failed:", ""] + [f"- `{n}`" for n in failures[:LIST_LIMIT]]
            if len(failures) > LIST_LIMIT:
                lines.append(f"- … and {len(failures) - LIST_LIMIT} more (see the uploaded results)")
    out = "\n".join(lines) + "\n\n"
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        open(target, "a").write(out)
    else:
        print(out)


if __name__ == "__main__":
    main()
