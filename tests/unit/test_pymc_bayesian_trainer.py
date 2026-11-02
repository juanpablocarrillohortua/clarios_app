"""The PyMC trainer's pieces that need no sampling, and the audit file it writes.

- the validation folds are scikit-learn's ``TimeSeriesSplit`` (checked against it);
- a window is standardised on its own rows, a 0/1 variable left as it is, and
  draws on that scale come back in kWh as the least-squares equation reads;
- the priors of the compiled PyMC model are those of the prior set it is
  given, read back by drawing from the model itself;
- the NetCDF audit file round-trips through the file store, which refuses it
  once a byte changes.

Skipped where PyMC, nutpie or ArviZ are not installed (the ``bayes`` extra; CI
installs no extras), as the import sweep of ``test_architecture.py`` is.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import TYPE_CHECKING

import numpy as np
import pytest

pytest.importorskip("pymc")
pytest.importorskip("nutpie")
pytest.importorskip("arviz")

import pymc as pm
import xarray as xr
from tests.fixtures.bayesian_models import orec_bayes_model

from energy.adapters import pymc_bayesian_trainer as trainer_module
from energy.adapters.file_bayesian_models import FileBayesianModelStore
from energy.adapters.pymc_bayesian_trainer import PymcBayesianTrainer, time_series_folds
from energy.domain.baseline_models import SPECS, ModelKey
from energy.domain.bayesian_models import (
    DIFFUSE,
    PRIOR_SETS,
    TIGHT,
    SamplerName,
    SamplingSettings,
    SigmaFamily,
)
from energy.domain.exceptions import DataQualityError, PosteriorUnavailableError
from energy.ports.baseline_models import TrainingRow
from energy.ports.bayesian_models import BayesianFit

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.unit

OREC = SPECS[ModelKey.OREC_MENSUAL]
DAILY = SPECS[ModelKey.FA_DIARIO]
#: Draws taken from a prior to read its scale back: enough for two decimals.
PRIOR_DRAWS = 40_000


def _daily_rows(days: int = 40) -> list[TrainingRow]:
    """Days with a weekly Sunday and a day without production every ten days."""
    rows = []
    for index in range(days):
        eq = 0.0 if index % 10 == 9 else 2_000.0 + 25.0 * index
        sunday = 1.0 if index % 7 == 6 else 0.0
        rows.append(
            TrainingRow(
                period=date(2026, 8, 1) + timedelta(days=index),
                target=10_000.0 + 15.0 * eq - 8_000.0 * sunday + 50.0 * (index % 3),
                features={"eq": eq, "domingo": sunday, "sin_eq": 1.0 if eq == 0 else 0.0},
            )
        )
    return rows


# =============================================================================
# Folds
# =============================================================================
@pytest.mark.parametrize(("n_rows", "splits", "window"), [(60, 24, 36), (40, 30, None), (10, 3, 2)])
def test_the_folds_are_time_series_split_exactly(
    n_rows: int, splits: int, window: int | None
) -> None:
    sklearn = pytest.importorskip("sklearn.model_selection")
    expected = [
        (list(train), int(test[0]))
        for train, test in sklearn.TimeSeriesSplit(
            n_splits=splits, test_size=1, max_train_size=window
        ).split(np.zeros(n_rows))
    ]

    folds = time_series_folds(n_rows, splits, window)

    assert [(list(train), test) for train, test in folds] == expected


# =============================================================================
# Standardising, and back to kWh
# =============================================================================
def test_a_window_is_standardised_on_its_own_rows_and_binaries_are_kept() -> None:
    frame = trainer_module._frame(_daily_rows(), DAILY)

    window = trainer_module._window(DAILY, frame)

    assert window.x.shape == (40, 3)
    assert window.y.shape == (40,)
    eq = window.x[:, 0]
    assert eq.mean() == pytest.approx(0.0, abs=1e-12)
    assert eq.std(ddof=1) == pytest.approx(1.0)
    # Sunday and "no production" stay 0/1: their coefficients read as kWh per such day.
    assert set(window.x[:, 1]) == {0.0, 1.0}
    assert set(window.x[:, 2]) == {0.0, 1.0}
    assert window.y.mean() == pytest.approx(0.0, abs=1e-12)
    assert window.y_sd == pytest.approx(float(frame["kwh"].std(ddof=1)))


def test_a_window_whose_energy_never_moved_is_refused() -> None:
    rows = [TrainingRow(row.period, 5_000.0, row.features) for row in _daily_rows()]
    frame = trainer_module._frame(rows, DAILY)

    with pytest.raises(DataQualityError, match="did not vary"):
        trainer_module._window(DAILY, frame)


def test_draws_on_the_standardised_scale_read_as_the_kwh_equation() -> None:
    """Any draw: its line in kWh equals intercept + sum(coefficient * (value - reference))."""
    frame = trainer_module._frame(_daily_rows(), DAILY)
    window = trainer_module._window(DAILY, frame)
    rng = np.random.default_rng(7)
    alpha, beta, sigma = rng.normal(size=5), rng.normal(size=(5, 3)), rng.uniform(0.1, 1, 5)

    intercept, coefficients, sigma_kwh = PymcBayesianTrainer._to_kwh(
        DAILY, window, alpha, beta, sigma
    )

    raw = frame[list(DAILY.feature_names)].to_numpy(dtype=float)
    standardised = alpha[None, :] + window.standardise(raw) @ beta.T
    from_scale = window.y_mean + window.y_sd * standardised
    references = np.array([feature.reference or 0.0 for feature in DAILY.features])
    from_equation = intercept[None, :] + (raw - references) @ coefficients.T
    np.testing.assert_allclose(from_equation, from_scale, rtol=1e-10)
    assert coefficients.shape == (5, 3)
    np.testing.assert_allclose(sigma_kwh, sigma * window.y_sd)


# =============================================================================
# The priors, read back from the PyMC model
# =============================================================================
@pytest.mark.parametrize("name", [DIFFUSE, TIGHT])
def test_the_model_s_priors_are_the_prior_set_s(name: str) -> None:
    priors = PRIOR_SETS[name]
    frame = trainer_module._frame(_daily_rows(), DAILY)
    window = trainer_module._window(DAILY, frame)
    trainer = PymcBayesianTrainer()
    model, compiled = trainer._model(DAILY, priors.sigma_family, SamplerName.PYMC, window)
    with model:
        pm.set_data(trainer._data(window, priors))

    alpha, beta, sigma = pm.draw(
        [model["alpha"], model["beta"], model["sigma"]], draws=PRIOR_DRAWS, random_seed=3
    )

    assert compiled is None  # PyMC's own sampler compiles nothing ahead
    assert beta.shape == (PRIOR_DRAWS, 3)
    assert float(np.mean(alpha)) == pytest.approx(0.0, abs=0.03 * priors.intercept_sd)
    assert float(np.std(alpha)) == pytest.approx(priors.intercept_sd, rel=0.02)
    assert np.std(beta, axis=0) == pytest.approx([priors.coefficient_sd] * 3, rel=0.02)
    # A half-normal's mean is its scale times sqrt(2 / pi).
    assert float(np.mean(sigma)) == pytest.approx(
        priors.sigma_scale * math.sqrt(2 / math.pi), rel=0.02
    )
    assert float(np.min(sigma)) >= 0.0


def test_a_half_cauchy_prior_builds_a_half_cauchy_model() -> None:
    frame = trainer_module._frame(_daily_rows(), DAILY)
    window = trainer_module._window(DAILY, frame)

    model, _ = PymcBayesianTrainer()._model(
        DAILY, SigmaFamily.HALF_CAUCHY, SamplerName.PYMC, window
    )

    sigma = pm.draw(model["sigma"], draws=PRIOR_DRAWS, random_seed=3)
    # A half-Cauchy has no mean, but its median is its scale.
    assert float(np.median(sigma)) == pytest.approx(10.0, rel=0.05)


def test_too_few_periods_are_refused_before_any_sampling() -> None:
    rows = _daily_rows(20)

    with pytest.raises(DataQualityError, match="Too few periods"):
        PymcBayesianTrainer().fit(
            DAILY,
            rows,
            priors=PRIOR_SETS[DIFFUSE],
            sampling=SamplingSettings(),
            # Refused on the row count, before the least-squares model is read.
            ml_model=None,  # type: ignore[arg-type]
        )


# =============================================================================
# The audit file, through the file store
# =============================================================================
def _audit_tree() -> xr.DataTree:
    """A small tree shaped as the trainer's: a posterior with chains and draws, and attributes."""
    rng = np.random.default_rng(11)
    posterior = xr.Dataset(
        {
            "alpha": (("chain", "draw"), rng.normal(size=(4, 50))),
            "beta": (("chain", "draw", "beta_dim_0"), rng.normal(size=(4, 50, 2))),
            "sigma": (("chain", "draw"), rng.uniform(0.5, 1.5, size=(4, 50))),
        },
        attrs={"priors": PRIOR_SETS[DIFFUSE].describe()},
    )
    observed = xr.Dataset({"obs": (("obs_dim_0",), rng.normal(size=36))})
    return xr.DataTree.from_dict({"posterior": posterior, "observed_data": observed})


def _store(root: Path) -> tuple[FileBayesianModelStore, xr.DataTree]:
    tree = _audit_tree()
    files = FileBayesianModelStore(root)
    files.replace(
        [
            BayesianFit(
                model=orec_bayes_model(),
                write_audit=lambda path: trainer_module._write(tree, path),
            )
        ]
    )
    return files, tree


def test_the_audit_file_round_trips_through_the_store(tmp_path: Path) -> None:
    files, tree = _store(tmp_path)

    stored = files.current(ModelKey.OREC_MENSUAL)

    assert stored is not None
    assert stored.audit_file is not None
    audit = tmp_path / ModelKey.OREC_MENSUAL.value / stored.audit_file
    assert audit.suffix == ".nc"
    back = xr.open_datatree(audit, engine="h5netcdf")
    try:
        assert set(back.children) == {"posterior", "observed_data"}
        posterior = back["posterior"].to_dataset()
        assert posterior["beta"].shape == (4, 50, 2)
        np.testing.assert_array_equal(posterior["alpha"].values, tree["posterior"]["alpha"].values)
        assert posterior.attrs["priors"].startswith("intercept ~ Normal(0, 10)")
    finally:
        back.close()
    # The summary the API serves is the model itself, draws included.
    assert stored.draws == orec_bayes_model().draws


def test_an_audit_file_changed_by_one_byte_is_refused(tmp_path: Path) -> None:
    files, _ = _store(tmp_path)
    stored = files.current(ModelKey.OREC_MENSUAL)
    assert stored is not None
    assert stored.audit_file is not None
    audit = tmp_path / ModelKey.OREC_MENSUAL.value / stored.audit_file

    data = bytearray(audit.read_bytes())
    data[len(data) // 2] ^= 0xFF
    audit.write_bytes(bytes(data))

    with pytest.raises(PosteriorUnavailableError):
        files.current(ModelKey.OREC_MENSUAL)
