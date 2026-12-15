"""The error-cap evaluator must understand named constants and ignore prose."""
from ..capability.test_error_actionability import _caps_in_source


def test_named_cap_is_measured_instead_of_skipped():
    source = "CAP = 500\ndef safe(exc):\n    return sanitize(str(exc), CAP)\n"
    assert _caps_in_source(source) == [500]


def test_documentation_is_not_executable_evidence():
    source = '\"\"\"sanitize(str(exc), 10)\"\"\"\ndef safe(exc):\n    return sanitize(str(exc), 300)\n'
    assert _caps_in_source(source) == [300]


def test_non_exception_sanitizing_is_not_an_error_cap():
    assert _caps_in_source("value = sanitize(payload, 9000)") == []
