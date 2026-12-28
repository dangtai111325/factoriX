"""Reject incomplete pytest JUnit evidence for a required, platform-specific job."""

from __future__ import annotations

import argparse
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def verify(report: Path, required: list[str]) -> int:
    root = ET.parse(report).getroot()
    cases = root.findall(".//testcase")
    if not cases:
        raise ValueError("No test cases recorded")
    for suite in root.iter("testsuite"):
        if any(int(suite.get(key, "0")) for key in ("skipped", "failures", "errors")):
            raise ValueError("Suite totals include skipped, failed or errored tests")
    seen: set[str] = set()
    for case in cases:
        name = case.get("name")
        if not name:
            raise ValueError("Unnamed test case")
        seen.add(name)
        for state in ("skipped", "failure", "error"):
            if case.find(state) is not None:
                raise ValueError(f"{name}: {state}")
    missing = sorted(set(required) - seen)
    if missing:
        raise ValueError("Missing required tests: " + ", ".join(missing))
    return len(cases)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--require", action="append", default=[], metavar="TEST_NAME")
    args = parser.parse_args()
    try:
        count = verify(args.report, args.require)
    except (ET.ParseError, OSError, ValueError) as exc:
        print(f"Required suite incomplete: {exc}", file=sys.stderr)
        return 1
    print(f"{count} test cases passed without skips")
    return 0


if __name__ == "__main__":
    sys.exit(main())
