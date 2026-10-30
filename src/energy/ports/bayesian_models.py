"""Ports of the Bayesian baseline models: their training, and where they are kept.

Layer: ports

Responsibility:
    Declares the two collaborators of
    :class:`~energy.services.bayesian_model_service.BayesianModelService`
    beyond those it shares with the least-squares models (the training rows
    and the least-squares trainer, of :mod:`energy.ports.baseline_models`):

    - :class:`BayesianTrainer` draws one model's posterior and judges it out
      of sample. It is the only collaborator that needs PyMC.
    - :class:`BayesianModelStore` keeps the trained models on disk: the full
      posterior as NetCDF, for audit, and a summary with thinned draws, for
      the API. It supersedes the earlier models and never overwrites them.

    A fit carries its audit copy as an opaque object with a writer, so the
    store writes the NetCDF without importing the library that made it.

Depends on:
    ``energy.domain``, standard library typing only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from energy.domain.baseline_models import BaselineModel, ModelKey, ModelSpec
    from energy.domain.bayesian_models import BayesianModel, PriorSet, SamplingSettings
    from energy.ports.baseline_models import TrainingRow


@dataclass(frozen=True, slots=True)
class BayesianFit:
    """A model just trained, with its full posterior not yet written.

    Attributes:
        model: the model, not yet stored (``trained_at`` is ``None``).
        write_audit: writes the full posterior (every chain, the prior, the
            log-likelihood, the predictive draws, the validation and the
            sensitivity fit) as NetCDF to the path it is given.
    """

    model: BayesianModel
    write_audit: Callable[[Path], None]


@runtime_checkable
class BayesianTrainer(Protocol):
    """Draws one model's posterior, and judges it out of sample."""

    def fit(
        self,
        spec: ModelSpec,
        rows: Sequence[TrainingRow],
        *,
        priors: PriorSet,
        sampling: SamplingSettings,
        ml_model: BaselineModel,
        sensitivity_priors: PriorSet | None = None,
    ) -> BayesianFit:
        """Fit a model on its window, validated one step ahead as the least-squares one.

        Args:
            spec: the model.
            rows: every period available, oldest first.
            priors: the priors of the fit.
            sampling: the sampler and its settings.
            ml_model: the least-squares model fitted on the same rows, whose
                folds the validation must repeat and whose figures it is
                compared with.
            sensitivity_priors: priors to fit the final window with again, or
                ``None`` to skip the sensitivity check.

        Returns:
            The fit. It is returned even when the chains did not converge:
            the caller reads :attr:`BayesianModel.converged` and decides.

        Raises:
            DataQualityError: if there are too few rows to validate it, or its
                folds are not the least-squares model's.
        """
        ...


@runtime_checkable
class BayesianModelStore(Protocol):
    """Keeps the trained models: one current model per key, the earlier ones kept."""

    def replace(self, fits: Sequence[BayesianFit]) -> Sequence[BayesianModel]:
        """Store new models, superseding the current one of each.

        Every file is written before any pointer moves, so a failure leaves
        the models in force as they were.

        Returns:
            The models, with the time they were stored and their audit file.
        """
        ...

    def current(self, key: ModelKey) -> BayesianModel | None:
        """Return the current model of that key, or ``None`` if it was never trained.

        Raises:
            PosteriorUnavailableError: if its files are missing or altered.
        """
        ...

    def list_current(self) -> Sequence[BayesianModel]:
        """Return the current model of every key that was trained."""
        ...


__all__ = ["BayesianFit", "BayesianModelStore", "BayesianTrainer"]
