"""The Bayesian baseline models: train them, refuse what did not converge, and serve them.

Layer: services

Responsibility:
    Trains the Bayesian counterparts of the baseline models (ADR 0013) on the
    same rows as the least-squares ones, fitting the least-squares model
    again on those very rows so the comparison cannot mix two trainings, and
    stores them (``energy models bayes train``). A model whose chains did not
    converge is reported and never stored. Serving needs only the store, so
    the API builds this service without PyMC.

Depends on:
    ``energy.domain``, ``energy.ports``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from energy.domain.baseline_models import SPECS, ModelKey, default_inputs
from energy.domain.bayesian_models import (
    DIFFUSE,
    PRIOR_SETS,
    TIGHT,
    SamplingSettings,
    forecast_from_draws,
)
from energy.domain.exceptions import (
    ConfigurationError,
    ConvergenceError,
    ModelNotTrainedError,
)
from energy.services.baseline_model_service import model_key

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from energy.domain.bayesian_models import BayesForecast, BayesianModel
    from energy.ports.baseline_models import BaselineTrainer, BaselineTrainingSource
    from energy.ports.bayesian_models import BayesianFit, BayesianModelStore, BayesianTrainer


class BayesianModelService:
    """Trains, stores and serves the Bayesian baseline models."""

    def __init__(
        self,
        store: BayesianModelStore,
        *,
        source: BaselineTrainingSource | None = None,
        ml_trainer: BaselineTrainer | None = None,
        trainer: BayesianTrainer | None = None,
    ) -> None:
        """Build the service.

        Args:
            store: where the models are kept.
            source: the rows to train on; needed by :meth:`train` only.
            ml_trainer: the least-squares trainer, refitted on the same rows;
                needed by :meth:`train` only.
            trainer: draws the posteriors; needed by :meth:`train` only.
        """
        self._store = store
        self._source = source
        self._ml_trainer = ml_trainer
        self._trainer = trainer

    def train(
        self,
        keys: Sequence[ModelKey] | None = None,
        *,
        priors: str = DIFFUSE,
        sampling: SamplingSettings | None = None,
        sensitivity: bool = True,
    ) -> list[BayesianFit]:
        """Train models; store nothing.

        Each model gets its least-squares counterpart refitted on the same
        rows, and, with ``sensitivity``, a second final fit with the tight
        priors. A fit is returned whether or not its chains converged.

        Args:
            keys: the models to train; every model when ``None``.
            priors: the name of the prior set in :data:`PRIOR_SETS`.
            sampling: the sampler and its settings; the defaults when ``None``.
            sensitivity: also fit the tight priors.

        Raises:
            ConfigurationError: without a source and both trainers, or for an
                unknown prior set.
        """
        if self._source is None or self._ml_trainer is None or self._trainer is None:
            raise ConfigurationError("Training needs a source of rows and both trainers")
        if priors not in PRIOR_SETS:
            raise ConfigurationError("Unknown prior set", priors=priors, known=sorted(PRIOR_SETS))
        settings = sampling or SamplingSettings()
        tight = PRIOR_SETS[TIGHT] if sensitivity and priors != TIGHT else None
        fits = []
        for key in keys or tuple(SPECS):
            spec = SPECS[key]
            rows = self._source.rows(spec)
            ml_model = self._ml_trainer.fit(spec, rows)
            fits.append(
                self._trainer.fit(
                    spec,
                    rows,
                    priors=PRIOR_SETS[priors],
                    sampling=settings,
                    ml_model=ml_model,
                    sensitivity_priors=tight,
                )
            )
        return fits

    def store(self, fits: Sequence[BayesianFit]) -> list[BayesianModel]:
        """Store fits, superseding the models in force, if every one converged.

        Raises:
            ConvergenceError: if any fit did not converge; nothing is stored.
        """
        failed = [fit.model.spec.key.value for fit in fits if not fit.model.converged]
        if failed:
            raise ConvergenceError("The chains did not converge: nothing was stored", models=failed)
        return list(self._store.replace(fits))

    def list_models(self) -> list[BayesianModel]:
        """Return the model in force of every key that was trained, in the order of the specs."""
        return list(self._store.list_current())

    def model(self, key: str) -> BayesianModel:
        """Return the model in force of that key.

        Raises:
            UnknownModelError: if no model has that key.
            ModelNotTrainedError: if it was never trained.
            PosteriorUnavailableError: if its files are missing or altered.
        """
        found = self._store.current(model_key(key))
        if found is None:
            raise ModelNotTrainedError("The Bayesian model has not been trained", model_key=key)
        return found

    def defaults(self, key: str) -> dict[str, float]:
        """Return the values a forecast of that model starts from, as the least-squares one's.

        Raises:
            UnknownModelError: if no model has that key.
            ModelNotTrainedError: if it was never trained.
            PosteriorUnavailableError: if its files are missing or altered.
        """
        return default_inputs(self.model(key))

    def forecast(self, key: str, inputs: Mapping[str, float]) -> BayesForecast:
        """Forecast the next period from the stored draws: no sampling.

        Raises:
            UnknownModelError: if no model has that key.
            ModelNotTrainedError: if it was never trained.
            PosteriorUnavailableError: if its files are missing or altered.
            InvalidForecastInputError: if a value is unknown, missing or out of range.
        """
        return forecast_from_draws(self.model(key), inputs)


__all__ = ["BayesianModelService"]
