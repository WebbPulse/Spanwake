"""The generic post-deploy suite, re-exported so pytest collects it here.

The session fixtures the suite's groups request live in `webbpulse.e2e.suite` beside the
groups, not in the registered plugin, so they are re-exported with them.
"""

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
    expected_unavailable,
    pytest_generate_tests,
    route_coverage,
    route_probes,
    uncovered_routes,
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
    "expected_unavailable",
    "pytest_generate_tests",
    "route_coverage",
    "route_probes",
    "uncovered_routes",
]
