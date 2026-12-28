from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from tests.required_report import verify


def test_required_report_accepts_parameterized_tests_and_nested_suites(tmp_path: Path):
    report = tmp_path / "suite.xml"
    report.write_text(
        '<testsuites><testsuite><testcase name="case[0]"/></testsuite>'
        '<testsuite><testcase name="case[1]"/></testsuite></testsuites>'
    )
    assert verify(report, ["case[0]", "case[1]"]) == 2


@pytest.mark.parametrize("state", ["skipped", "failure", "error"])
def test_one_good_case_does_not_mask_an_incomplete_case(tmp_path: Path, state: str):
    report = tmp_path / "suite.xml"
    report.write_text(
        f'<testsuite><testcase name="ok"/><testcase name="other"><{state}/></testcase></testsuite>'
    )
    with pytest.raises(ValueError, match=state):
        verify(report, ["ok"])


def test_empty_incomplete_and_corrupt_reports_do_not_pass(tmp_path: Path):
    report = tmp_path / "suite.xml"
    with pytest.raises(FileNotFoundError):
        verify(report, [])
    report.write_text("<testsuite")
    with pytest.raises(ET.ParseError):
        verify(report, [])
    report.write_text('<testsuite skipped="1"><testcase name="ok"/></testsuite>')
    with pytest.raises(ValueError, match="totals"):
        verify(report, [])
    report.write_text("<testsuite/>")
    with pytest.raises(ValueError, match="No test cases"):
        verify(report, [])
    report.write_text('<testsuite><testcase name="other"/></testsuite>')
    with pytest.raises(ValueError, match="Missing required tests"):
        verify(report, ["mandatory"])
