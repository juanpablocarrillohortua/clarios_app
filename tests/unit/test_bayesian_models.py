"""The Bayesian models' domain: its verdicts, the served draws, forecasts and the model whole.

Every threshold is the domain's own (:data:`~energy.domain.bayesian_models.MAX_R_HAT`
and the others); the API and the app only repeat what these properties say. The
forecasts are of :func:`~tests.fixtures.bayesian_models.orec_bayes_model`, whose
four draws are round, so every expected figure is worked out by hand.
"""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import date

import pytest
from tests.fixtures.bayesian_models import DRAWS, orec_bayes_model

from energy.domain.baseline_models import FeatureRange
from energy.domain.bayesian_models import (
    COVERAGE_Z,
    DIFFUSE,
    PPC_P_HIGH,
    PPC_P_LOW,
    PRIOR_SETS,
    TIGHT,
    CoverageCheck,
    Diagnostics,
    PosteriorDraws,
    PpcStatistic,
    ResidualCheck,
    Sensitivity,
    SensitivityItem,
    Side,
    SigmaFamily,
    Timings,
    bayesian_equation,
    describe_bayesian_model,
    equal_tailed,
    forecast_from_draws,
    quantile,
)
from energy.domain.exceptions import InvalidForecastInputError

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


# =============================================================================
# The draws the API serves
# =============================================================================
def test_draws_have_one_value_each_and_say_how_many() -> None:
    assert DRAWS.size == 4


@pytest.mark.parametrize(
    "broken",
    [
        {"sigma": (1_000.0,) * 3},
        {"noise": ()},
        {"coefficients": {"eq": (5.0,) * 4, "dias": (6_000.0,) * 5}},
    ],
)
def test_draws_of_unequal_length_are_refused(broken: dict[str, object]) -> None:
    fields: dict[str, object] = {
        "intercept": DRAWS.intercept,
        "coefficients": DRAWS.coefficients,
        "sigma": DRAWS.sigma,
        "noise": DRAWS.noise,
    }
    with pytest.raises(ValueError, match="unequal or zero length"):
        PosteriorDraws(**{**fields, **broken})  # type: ignore[arg-type]


def test_no_draw_at_all_is_refused() -> None:
    with pytest.raises(ValueError, match="unequal or zero length"):
        PosteriorDraws(intercept=(), coefficients={}, sigma=(), noise=())


@pytest.mark.parametrize(
    ("q", "expected"), [(0.0, 1.0), (0.5, 2.5), (1.0, 4.0), (0.1, 1.3), (0.97, 3.91)]
)
def test_quantiles_interpolate_as_numpy_does(q: float, expected: float) -> None:
    assert quantile([1.0, 2.0, 3.0, 4.0], q) == pytest.approx(expected)


def test_a_quantile_of_nothing_is_refused() -> None:
    with pytest.raises(ValueError, match="no values"):
        quantile([], 0.5)


def test_an_equal_tailed_interval_leaves_the_same_mass_on_each_side() -> None:
    values = [float(value) for value in range(101)]

    assert equal_tailed(values, 0.94) == pytest.approx((3.0, 97.0))


# =============================================================================
# A forecast from fixed draws
# =============================================================================
def test_a_forecast_is_worked_out_from_every_draw() -> None:
    """The fixture's four draws, for 70,000 EQ in a 31-day month.

    The lines are 448,000, 464,000, 462,000 and 450,000 kWh (mean 456,000);
    with each draw's noise (sigma 1,000 times -1, +1, +0.5, -0.5) the
    periods are 447,000, 465,000, 462,500 and 449,500.
    """
    result = forecast_from_draws(orec_bayes_model(), {"eq": 70_000, "dias": 31})

    assert result.period == date(2026, 7, 1)
    assert result.prediction == pytest.approx(456_000.0)
    assert result.median == pytest.approx(456_000.0)
    # 3 % in each tail of four values: 0.09 and 2.91 of the way along them.
    assert (result.credible_low, result.credible_high) == pytest.approx((448_180.0, 463_820.0))
    assert (result.low, result.high) == pytest.approx((447_225.0, 464_775.0))
    assert (result.low_90, result.high_90) == pytest.approx((447_375.0, 464_625.0))
    assert result.intercept == pytest.approx(100_000.0)
    eq, days = result.terms
    assert (eq.coefficient, eq.contribution) == pytest.approx((5.0, 350_000.0))
    assert (days.coefficient, days.reference, days.contribution) == (6_000.0, 30.0, 6_000.0)
    assert result.per_unit == pytest.approx(456_000.0 / 70_000)
    assert result.outside_training == ()


def test_a_forecast_says_what_lies_outside_the_training_range() -> None:
    result = forecast_from_draws(orec_bayes_model(), {"eq": 95_000, "dias": 31})

    assert result.outside_training == ("eq",)


def test_a_forecast_without_production_has_no_kwh_per_eq() -> None:
    result = forecast_from_draws(orec_bayes_model(), {"eq": 0, "dias": 30})

    assert result.per_unit is None
    assert result.prediction == pytest.approx(100_000.0)


def test_the_predictive_interval_never_goes_below_zero() -> None:
    model = replace(orec_bayes_model(), draws=replace(DRAWS, intercept=(-1_000.0,) * 4))

    result = forecast_from_draws(model, {"eq": 0, "dias": 30})

    assert result.low == 0.0
    assert result.low_90 == 0.0
    assert result.prediction == pytest.approx(-1_000.0)


@pytest.mark.parametrize(
    "inputs", [{"eq": 70_000}, {"eq": 70_000, "dias": 31, "lunes": 1}, {"eq": -1, "dias": 31}]
)
def test_a_forecast_refuses_missing_unknown_or_invalid_values(inputs: dict[str, float]) -> None:
    with pytest.raises(InvalidForecastInputError):
        forecast_from_draws(orec_bayes_model(), inputs)


def test_the_same_values_always_give_the_same_forecast() -> None:
    model = orec_bayes_model()

    first = forecast_from_draws(model, {"eq": 72_000, "dias": 31})
    assert forecast_from_draws(model, {"eq": 72_000, "dias": 31}) == first


# =============================================================================
# The model as a whole
# =============================================================================
def test_the_equation_reads_as_the_least_squares_one_plus_its_noise() -> None:
    assert bayesian_equation(orec_bayes_model()) == (
        "kwh = 100,000 + 5.00 * eq + 6,000 * (dias - 30) + Normal(0, sigma)"
    )


def test_the_summary_names_every_part_of_the_model() -> None:
    lines = describe_bayesian_model(orec_bayes_model())

    assert lines[0].startswith("orec_mensual: kwh = 100,000")
    assert any(line.startswith("  final fit:") and line.endswith("(ok)") for line in lines)
    # Two autocorrelations are shown, so the line says two lags.
    assert any(line.startswith("  residual ACF lags 1-2: +0.07, -0.12") for line in lines)
    assert any("data-dominated" in line for line in lines)


def test_a_model_converged_only_when_every_fit_did() -> None:
    model = orec_bayes_model()
    failed = Diagnostics(max_r_hat=1.2, min_ess_bulk=50.0, min_ess_tail=50.0, divergences=9)
    assert model.sensitivity is not None

    assert model.converged
    assert not replace(model, fold_diagnostics=failed).converged
    assert not replace(model, sensitivity=replace(model.sensitivity, diagnostics=failed)).converged
    assert replace(model, sensitivity=None).converged


def test_a_model_finds_its_coefficients_and_ranges() -> None:
    model = orec_bayes_model()

    assert model.coefficient("dias").mean == 6_000.0
    assert model.range_of("eq") == FeatureRange("eq", 40_000.0, 90_000.0)
    assert model.range_of("domingo") is None
    with pytest.raises(KeyError):
        model.coefficient("domingo")


def test_the_priors_are_written_once_and_described_in_one_line() -> None:
    diffuse, tight = PRIOR_SETS[DIFFUSE], PRIOR_SETS[TIGHT]

    assert (diffuse.intercept_sd, diffuse.coefficient_sd, diffuse.sigma_scale) == (10, 10, 10)
    # The sensitivity check is ten times narrower.
    assert (tight.intercept_sd, tight.coefficient_sd, tight.sigma_scale) == (1, 1, 1)
    assert diffuse.describe() == (
        "intercept ~ Normal(0, 10), coefficient ~ Normal(0, 10), sigma ~ HalfNormal(10),"
        " on the standardised scale"
    )
    cauchy = replace(diffuse, sigma_family=SigmaFamily.HALF_CAUCHY)
    assert "sigma ~ HalfCauchy(10)" in cauchy.describe()


@pytest.mark.parametrize(("shift", "dominated"), [(0.05, True), (0.099, True), (0.1, False)])
def test_the_data_dominate_when_no_parameter_moves_a_tenth_of_its_sd(
    shift: float, dominated: bool
) -> None:
    sensitivity = Sensitivity(
        PRIOR_SETS[TIGHT],
        (
            SensitivityItem("eq", 5.0, 5.0, 0.1, 0.01, 0.98),
            SensitivityItem("dias", 6_000.0, 6_090.0, 900.0, shift, 0.97),
        ),
        CONVERGED,
    )

    assert sensitivity.max_shift_in_sd == shift
    assert sensitivity.data_dominated is dominated


def test_a_parameter_excludes_zero_only_when_its_interval_does() -> None:
    model = orec_bayes_model()
    holds_zero = replace(model.coefficient("dias"), hdi_low=-500.0)

    assert model.coefficient("dias").excludes_zero
    assert not holds_zero.excludes_zero


def test_the_timings_add_up() -> None:
    assert Timings(12.8, 6.0, 2.0, 0.3).total_seconds == pytest.approx(21.1)
