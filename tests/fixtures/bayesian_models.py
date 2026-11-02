"""Stand-ins for the Bayesian baseline models: a hand-made model, and a store in memory.

:func:`orec_bayes_model` builds a model whose four posterior draws are round
and known, so a test can work out every forecast by hand:

==========  =========  =====  =====  =====  =====
draw         intercept   eq    dias  sigma  noise
==========  =========  =====  =====  =====  =====
0              99,000    4.9  6,000  1,000   -1.0
1             101,000    5.1  6,000  1,000   +1.0
2              99,000    5.1  6,000  1,000   +0.5
3             101,000    4.9  6,000  1,000   -0.5
==========  =========  =====  =====  =====  =====

The intercept is measured with ``dias`` at 30, so the posterior means give
``kwh = 100,000 + 5 * eq + 6,000 * (dias - 30)``, the least-squares model of
``tests/fixtures/baseline_models.py``. The store keeps the promises of
:class:`~energy.ports.bayesian_models.BayesianModelStore`, and can be told to
refuse as an altered file would.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

from tests.fixtures.baseline_models import METRICS

from energy.domain.baseline_models import INTERCEPT, SPECS, FeatureRange, ModelKey
from energy.domain.bayesian_models import (
    DIFFUSE,
    PRIOR_SETS,
    SIGMA,
    TIGHT,
    BayesHistoryPoint,
    BayesianModel,
    BayesMetrics,
    Density,
    Diagnostics,
    LooResult,
    ParameterPosterior,
    PosteriorDraws,
    PosteriorPredictiveCheck,
    PpcDensity,
    PpcStatistic,
    ResidualCheck,
    SamplingSettings,
    Scaling,
    Sensitivity,
    SensitivityItem,
    Timings,
)
from energy.domain.exceptions import PosteriorUnavailableError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from energy.ports.bayesian_models import BayesianFit

TRAINED_AT = datetime(2026, 10, 29, 12, 0, tzinfo=UTC)
CONVERGED = Diagnostics(max_r_hat=1.001, min_ess_bulk=4_000.0, min_ess_tail=3_000.0, divergences=0)

DRAWS = PosteriorDraws(
    intercept=(99_000.0, 101_000.0, 99_000.0, 101_000.0),
    coefficients={"eq": (4.9, 5.1, 5.1, 4.9), "dias": (6_000.0,) * 4},
    sigma=(1_000.0,) * 4,
    noise=(-1.0, 1.0, 0.5, -0.5),
)


def _parameter(
    name: str, mean: float, sd: float, ols: float, prior_sd: float | None = None
) -> ParameterPosterior:
    grid = (mean - 2 * sd, mean, mean + 2 * sd)
    return ParameterPosterior(
        name=name,
        mean=mean,
        median=mean,
        sd=sd,
        hdi_low=mean - 1.88 * sd,
        hdi_high=mean + 1.88 * sd,
        prob_positive=1.0,
        ols=ols,
        density=Density(grid, (0.1, 0.4, 0.1)),
        prior_density=None if prior_sd is None else Density(grid, (0.01, 0.01, 0.01)),
        prior_sd=prior_sd,
    )


def orec_bayes_model() -> BayesianModel:
    """OREC's monthly Bayesian model, over the history of the least-squares fixture.

    Three months, the last two validated; the last month is 2026-06, so the
    next is 2026-07 (31 days).
    """
    months = [date(2026, 4, 1), date(2026, 5, 1), date(2026, 6, 1)]
    eqs = [60_000.0, 70_000.0, 80_000.0]
    history = tuple(
        BayesHistoryPoint(
            period=month,
            actual=100_000.0 + 5 * eq,
            inputs={"eq": eq, "dias": 30.0},
            predicted=None if index == 0 else 100_000.0 + 5 * eq + 1_000.0,
            low_94=None if index == 0 else 100_000.0 + 5 * eq - 40_000.0,
            high_94=None if index == 0 else 100_000.0 + 5 * eq + 42_000.0,
            low_90=None if index == 0 else 100_000.0 + 5 * eq - 30_000.0,
            high_90=None if index == 0 else 100_000.0 + 5 * eq + 32_000.0,
            ml_predicted=None if index == 0 else 100_000.0 + 5 * eq + 1_200.0,
            naive=None if index == 0 else 100_000.0 + 5 * eqs[index - 1],
        )
        for index, (month, eq) in enumerate(zip(months, eqs, strict=True))
    )
    return BayesianModel(
        spec=SPECS[ModelKey.OREC_MENSUAL],
        priors=PRIOR_SETS[DIFFUSE],
        sampling=SamplingSettings(),
        intercept=_parameter(INTERCEPT, 100_000.0, 1_000.0, ols=100_000.0),
        coefficients=(
            _parameter("eq", 5.0, 0.1, ols=5.0, prior_sd=4_000.0),
            _parameter("dias", 6_000.0, 900.0, ols=6_000.0, prior_sd=500_000.0),
        ),
        sigma=_parameter(SIGMA, 1_000.0, 100.0, ols=980.0, prior_sd=400_000.0),
        metrics=BayesMetrics(
            point=replace(METRICS, validation_mae=27_044.0),
            coverage_94=0.875,
            coverage_90=0.792,
            mean_width_94=82_000.0,
            mean_width_90=62_000.0,
            ml_coverage_90=0.833,
        ),
        ml_metrics=METRICS,
        diagnostics=CONVERGED,
        fold_diagnostics=Diagnostics(
            max_r_hat=1.004, min_ess_bulk=3_900.0, min_ess_tail=2_700.0, divergences=0
        ),
        failed_folds=(),
        history=history,
        ranges=(FeatureRange("eq", 40_000.0, 90_000.0), FeatureRange("dias", 28.0, 31.0)),
        training_start=months[0],
        training_end=months[-1],
        n_training=3,
        coverage=1.0,
        scaling=Scaling(
            target_mean=450_000.0,
            target_sd=50_000.0,
            feature_means={"eq": 70_000.0, "dias": 30.0},
            feature_sds={"eq": 10_000.0, "dias": 1.0},
        ),
        loo=LooResult(
            elpd_loo=-7.6,
            se_loo=4.5,
            p_loo=3.95,
            pareto_k_threshold=0.7,
            pareto_k_good=3,
            pareto_k_bad=0,
            pareto_k_very_bad=0,
            max_pareto_k=0.2,
            elpd_waic=-7.5,
            se_waic=4.4,
            p_waic=3.9,
        ),
        ppc=PosteriorPredictiveCheck(
            statistics=(
                PpcStatistic("mean", 450_000.0, 450_100.0, 440_000.0, 460_000.0, 0.49),
                PpcStatistic("sd", 50_000.0, 52_000.0, 30_000.0, 80_000.0, 0.55),
                PpcStatistic("min", 400_000.0, 395_000.0, 340_000.0, 430_000.0, 0.4),
                PpcStatistic("max", 500_000.0, 505_000.0, 470_000.0, 560_000.0, 0.6),
            ),
            density=PpcDensity(
                x=(410_000.0, 450_000.0, 490_000.0),
                observed=(0.3, 0.4, 0.3),
                replicated_mean=(0.3, 0.4, 0.3),
                replicated_low=(0.1, 0.2, 0.1),
                replicated_high=(0.5, 0.6, 0.5),
            ),
        ),
        residuals=ResidualCheck(
            periods=tuple(months),
            residuals=(-500.0, 1_000.0, -500.0),
            acf=(0.07, -0.12),
            band=1.13,
            ljung_box_lags=1,
            ljung_box_stat=0.03,
            ljung_box_p=0.86,
        ),
        sensitivity=Sensitivity(
            priors=PRIOR_SETS[TIGHT],
            items=(
                SensitivityItem(INTERCEPT, 100_000.0, 100_050.0, 1_000.0, 0.05, 0.98),
                SensitivityItem("eq", 5.0, 4.999, 0.1, 0.01, 0.99),
                SensitivityItem("dias", 6_000.0, 5_990.0, 900.0, 0.011, 0.97),
                SensitivityItem(SIGMA, 1_000.0, 995.0, 100.0, 0.05, 0.99),
            ),
            diagnostics=CONVERGED,
        ),
        draws=DRAWS,
        timings=Timings(
            compile_seconds=12.8, folds_seconds=6.0, final_seconds=2.0, sensitivity_seconds=0.3
        ),
        trained_at=TRAINED_AT,
        audit_file="20261029T120000000000Z.nc",
        audit_sha256="0" * 64,
    )


class InMemoryBayesianModelStore:
    """Every model ever stored, the latest of each key current; it may refuse as an altered file.

    Attributes:
        unavailable: keys whose files a test pretends are altered: reading one
            raises :class:`~energy.domain.exceptions.PosteriorUnavailableError`.
    """

    def __init__(self, *models: BayesianModel) -> None:
        self.rows: list[tuple[BayesianModel, bool]] = [(model, True) for model in models]
        self.unavailable: set[ModelKey] = set()

    def replace(self, fits: Sequence[BayesianFit]) -> list[BayesianModel]:
        keys = {fit.model.spec.key for fit in fits}
        self.rows = [
            (model, current and model.spec.key not in keys) for model, current in self.rows
        ]
        stored = [replace(fit.model, trained_at=TRAINED_AT) for fit in fits]
        self.rows += [(model, True) for model in stored]
        return stored

    def current(self, key: ModelKey) -> BayesianModel | None:
        if key in self.unavailable:
            raise PosteriorUnavailableError(
                "The summary does not match its pointer", model_key=key.value
            )
        return next(
            (model for model, current in self.rows if current and model.spec.key is key), None
        )

    def list_current(self) -> list[BayesianModel]:
        return [
            model
            for key in SPECS
            for model, current in self.rows
            if current and model.spec.key is key and (self.current(key) is not None)
        ]
