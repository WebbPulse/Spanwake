"""The generic post-deploy suite, re-exported so pytest collects it here."""

from webbpulse.e2e.suite import (
    TestAccessLogHealth,
    TestBrowser,
    TestCoverage,
    TestFrontend,
    TestHygiene,
    TestIdentity,
    TestReachability,
    TestRouteCoverage,
    TestRouteCut,
    pytest_generate_tests,
)

__all__ = [
    "TestAccessLogHealth",
    "TestBrowser",
    "TestCoverage",
    "TestFrontend",
    "TestHygiene",
    "TestIdentity",
    "TestReachability",
    "TestRouteCoverage",
    "TestRouteCut",
    "pytest_generate_tests",
]
