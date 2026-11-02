"""The Bayesian models' domain: its verdicts on convergence, the PPC, residuals and coverage.

Every threshold is the domain's own (:data:`~energy.domain.bayesian_models.MAX_R_HAT`
and the others); the API and the app only repeat what these properties say.
"""

from __future__ import annotations

import math

import pytest

from energy.domain.bayesian_models import (
    COVERAGE_Z,
    PPC_P_HIGH,
    PPC_P_LOW,
    CoverageCheck,
    Diagnostics,
    PpcStatistic,
    ResidualCheck,
    Side,
)

CONVERGED = Diagnostics(max_r_hat=1.001, min_ess_bulk=4_000.0, min_ess_tail=3_000.0, divergences=0)


# =============================================================================
# Convergence
# =============================================================================
def test_a_converged_fit_passes_every_check() -> None:
    assert CONVERGED.r_hat_passed
    assert CONVERGED.ess_bulk_passed
    assert CONVERGED.ess_tail_passed
    assert CONVERGED.divergences_passed
    assert CONVERGED.passed
    assert CONVERGED.failures() == []


def test_each_check_fails_on_its_own() -> None:
    failed = Diagnostics(max_r_hat=1.02, min_ess_bulk=399.0, min_ess_tail=4_000.0, divergences=1)

    assert (failed.r_hat_passed, failed.ess_bulk_passed) == (False, False)
    assert (failed.ess_tail_passed, failed.divergences_passed) == (True, False)
    assert failed.failures() == ["R-hat 1.020 > 1.01", "bulk ESS 399 < 400", "1 divergences"]


def test_the_thresholds_themselves_pass() -> None:
    edge = Diagnostics(max_r_hat=1.01, min_ess_bulk=400.0, min_ess_tail=400.0, divergences=0)

    assert edge.passed


def test_a_missing_r_hat_or_ess_fails() -> None:
    # ArviZ gives NaN for a parameter that never moved: that is no evidence of convergence.
    nan = Diagnostics(max_r_hat=math.nan, min_ess_bulk=math.nan, min_ess_tail=500.0, divergences=0)

    assert not nan.r_hat_passed
    assert not nan.ess_bulk_passed
    assert not nan.passed


# =============================================================================
# The posterior predictive check
# =============================================================================
def _statistic(p_value: float) -> PpcStatistic:
    return PpcStatistic("min", 400.0, 380.0, 350.0, 410.0, p_value)


@pytest.mark.parametrize(
    ("p_value", "side"),
    [
        (0.5, None),
        (PPC_P_LOW, None),
        (PPC_P_HIGH, None),
        # Almost every replicated minimum is lower: the real one sits above them.
        (0.002, Side.ABOVE),
        (0.99, Side.BELOW),
    ],
)
def test_a_statistic_fails_outside_the_range_and_says_which_way(
    p_value: float, side: Side | None
) -> None:
    statistic = _statistic(p_value)

    assert statistic.side is side
    assert statistic.passed is (side is None)


# =============================================================================
# The residuals
# =============================================================================
@pytest.mark.parametrize(("p_value", "independent"), [(0.2, True), (0.05, True), (0.049, False)])
def test_ljung_box_finds_autocorrelation_below_its_alpha(p_value: float, independent: bool) -> None:
    check = ResidualCheck((), (), (0.1,), 0.3, 1, 1.0, p_value)

    assert check.independent is independent


# =============================================================================
# Coverage
# =============================================================================
def test_coverage_agrees_within_its_binomial_range() -> None:
    check = CoverageCheck.of(0.94, 0.875, 24)
    reach = COVERAGE_Z * math.sqrt(0.94 * 0.06 / 24)

    assert check.low == pytest.approx(0.94 - reach)
    # Above 1 nothing can be: the range stops there.
    assert check.high == 1.0
    assert check.passed
    assert check.side is None


def test_too_little_coverage_is_too_narrow_an_interval() -> None:
    check = CoverageCheck.of(0.94, 0.70, 24)

    assert check.side is Side.BELOW
    assert not check.passed


def test_too_much_coverage_is_too_wide_an_interval() -> None:
    # With many periods the range is narrow: 90 % of the periods inside a 50 % interval is too many.
    check = CoverageCheck.of(0.5, 0.9, 100)

    assert check.high == pytest.approx(0.5 + COVERAGE_Z * 0.05)
    assert check.side is Side.ABOVE


def test_coverage_without_periods_does_not_divide_by_zero() -> None:
    check = CoverageCheck.of(0.94, 0.0, 0)

    assert check.low == 0.0
    assert check.passed
