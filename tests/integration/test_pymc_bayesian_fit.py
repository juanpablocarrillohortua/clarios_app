"""A real Bayesian fit on synthetic data: the sampler recovers known coefficients and converges.

Integration across the sampler (nutpie), PyMC, ArviZ, the least-squares
trainer and the file store, on one process; it needs no database. The data
are 60 months of ``kwh = 100,000 + 5 * eq + 6,000 * (dias - 30) + noise``
with a seeded normal noise of 3,000 kWh, and OREC's spec trimmed to six
validation periods and 500 draws a chain, so the whole fit (six folds, the
final fit and the sensitivity fit) takes well under a minute.

Skipped where the ``bayes`` and ``analytics`` extras are not installed (CI).
"""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING

import numpy as np
import pytest

pytest.importorskip("pymc")
pytest.importorskip("nutpie")
pytest.importorskip("arviz")
pytest.importorskip("sklearn")
pytest.importorskip("statsmodels")

import xarray as xr

from energy.adapters.file_bayesian_models import FileBayesianModelStore
from energy.adapters.pymc_bayesian_trainer import PymcBayesianTrainer
from energy.adapters.sklearn_baseline_trainer import SklearnBaselineTrainer
from energy.domain.baseline_models import SPECS, ModelKey
from energy.domain.bayesian_models import (
    DIFFUSE,
    PRIOR_SETS,
    SERVED_DRAWS,
    TIGHT,
    BayesianModel,
    SamplingSettings,
    forecast_from_draws,
)
from energy.domain.exceptions import PosteriorUnavailableError
from energy.ports.baseline_models import TrainingRow

if TYPE_CHECKING:
    from pathlib import Path

    from energy.ports.bayesian_models import BayesianFit

pytestmark = pytest.mark.integration

MONTHS = 60
NOISE_SD = 3_000.0
SPEC = replace(SPECS[ModelKey.OREC_MENSUAL], validation_periods=6)
SAMPLING = SamplingSettings(tune=500, draws=500)


def _month(index: int) -> date:
    year, month = divmod(2021 * 12 + index, 12)
    return date(year, month + 1, 1)


def _rows() -> list[TrainingRow]:
    rng = np.random.default_rng(2026)
    rows = []
    for index in range(MONTHS):
        month = _month(index)
        days = float((_month(index + 1) - month).days)
        eq = 50_000.0 + 10_000.0 * math.sin(index / 3) + 300.0 * index
        noise = float(rng.normal(0.0, NOISE_SD))
        rows.append(
            TrainingRow(
                period=month,
                target=100_000.0 + 5 * eq + 6_000.0 * (days - 30) + noise,
                features={"eq": eq, "dias": days},
            )
        )
    return rows


@pytest.fixture(scope="module")
def fitted() -> BayesianFit:
    rows = _rows()
    ml_model = SklearnBaselineTrainer().fit(SPEC, rows)
    return PymcBayesianTrainer().fit(
        SPEC,
        rows,
        priors=PRIOR_SETS[DIFFUSE],
        sampling=SAMPLING,
        ml_model=ml_model,
        sensitivity_priors=PRIOR_SETS[TIGHT],
    )


@pytest.fixture(scope="module")
def model(fitted: BayesianFit) -> BayesianModel:
    return fitted.model


def test_every_fit_converged(model: BayesianModel) -> None:
    assert model.diagnostics.passed, model.diagnostics.failures()
    assert model.fold_diagnostics.passed, model.fold_diagnostics.failures()
    assert model.failed_folds == ()
    assert model.sensitivity is not None
    assert model.sensitivity.diagnostics.passed
    assert model.converged


def test_the_known_coefficients_are_recovered(model: BayesianModel) -> None:
    """Each mean lies within three posterior sd of the truth, and agrees with least squares.

    A 94 % interval misses the truth one time in seventeen, so asserting that
    it holds the truth would test the seed. With this seed the noise puts the
    days' least-squares estimate itself 2.5 standard errors low (4,371 kWh,
    se 643, against 6,000): the posterior must follow the data there, not the
    truth.
    """
    eq, days = model.coefficient("eq"), model.coefficient("dias")

    for parameter, truth in ((eq, 5.0), (days, 6_000.0), (model.sigma, NOISE_SD)):
        assert abs(parameter.mean - truth) <= 3 * parameter.sd, parameter.name
    assert eq.hdi_low <= 5.0 <= eq.hdi_high
    # With diffuse priors the posterior mean is the least-squares estimate, to sampling noise.
    for parameter in (eq, days, model.intercept):
        assert parameter.ols is not None
        assert parameter.hdi_low <= parameter.ols <= parameter.hdi_high
        assert parameter.mean == pytest.approx(parameter.ols, abs=0.1 * parameter.sd)
    assert eq.excludes_zero
    assert eq.prob_positive == 1.0


def test_the_validation_is_the_least_squares_one(model: BayesianModel) -> None:
    validated = [point for point in model.history if point.predicted is not None]

    assert [point.period for point in validated] == [_month(index) for index in range(54, 60)]
    assert all(point.low_94 is not None and point.high_94 is not None for point in validated)
    assert model.metrics.point.validation_periods == 6
    assert 0.0 <= model.metrics.coverage_94 <= 1.0
    assert model.ml_metrics.validation_periods == 6


def test_the_summary_has_every_part_the_api_serves(model: BayesianModel) -> None:
    assert model.draws.size == SERVED_DRAWS
    assert model.n_training == 36
    assert [statistic.name for statistic in model.ppc.statistics] == ["mean", "sd", "min", "max"]
    assert len(model.residuals.residuals) == 36
    assert 1 <= len(model.residuals.acf) <= 14
    assert model.residuals.band == pytest.approx(1.96 / math.sqrt(36))
    assert model.loo.pareto_k_good + model.loo.pareto_k_bad + model.loo.pareto_k_very_bad == 36
    assert model.sensitivity is not None
    assert model.sensitivity.data_dominated


def test_its_forecast_is_near_the_true_line(model: BayesianModel) -> None:
    result = forecast_from_draws(model, {"eq": 70_000, "dias": 31})

    truth = 100_000.0 + 5 * 70_000 + 6_000.0
    assert result.credible_low < result.prediction < result.credible_high
    assert result.low < result.credible_low
    assert result.low <= truth <= result.high


def test_the_audit_file_holds_the_whole_posterior_and_the_prior(
    fitted: BayesianFit, tmp_path: Path
) -> None:
    store = FileBayesianModelStore(tmp_path)
    (stored,) = store.replace([fitted])
    assert stored.audit_file is not None
    audit = tmp_path / ModelKey.OREC_MENSUAL.value / stored.audit_file

    tree = xr.open_datatree(audit, engine="h5netcdf")
    try:
        groups = set(tree.children)
        assert {"posterior", "prior", "log_likelihood", "posterior_predictive"} <= groups
        posterior = tree["posterior"].to_dataset()
        assert posterior["alpha"].shape == (SAMPLING.chains, SAMPLING.draws)
        assert posterior["beta"].shape == (SAMPLING.chains, SAMPLING.draws, 2)
        # The prior drawn into the file is the diffuse one: sd 10 on the standardised scale.
        prior = tree["prior"].to_dataset()
        assert float(prior["beta"].std()) == pytest.approx(10.0, rel=0.1)
    finally:
        tree.close()

    data = bytearray(audit.read_bytes())
    data[-100] ^= 0xFF
    audit.write_bytes(bytes(data))
    with pytest.raises(PosteriorUnavailableError):
        store.current(ModelKey.OREC_MENSUAL)
