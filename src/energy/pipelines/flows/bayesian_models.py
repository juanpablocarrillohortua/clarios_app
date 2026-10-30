"""Train the Bayesian baseline models, and read the ones in force.

Layer: pipelines

Responsibility:
    The composition root of the Bayesian models' training (ADR 0013). It
    wires :class:`~energy.services.bayesian_model_service.BayesianModelService`
    to the same sources as the least-squares models (the energy workbooks and
    Gold's daily production), the least-squares trainer (refitted on the same
    rows), the PyMC trainer, and the store in ``BAYES_MODELS_DIR``.

    Training runs on the host (``make models-bayes-train``), like the
    least-squares one: it needs the workbooks of ``data/`` and the ``bayes``
    and ``analytics`` extras, which no image installs. The trainers are
    imported only when training, so reading the models needs neither.

Depends on:
    ``energy.services``, ``energy.adapters``, ``energy.db.session``, ``energy.core``.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy.exc import SQLAlchemyError

from energy.adapters.energy_workbooks import EnergyWorkbookSource
from energy.adapters.file_bayesian_models import FileBayesianModelStore
from energy.adapters.postgres_baseline_models import PostgresDailyProduction
from energy.core.settings import get_settings
from energy.db.session import get_engine
from energy.domain.exceptions import ConfigurationError, DatabaseUnavailableError
from energy.services.bayesian_model_service import BayesianModelService

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.engine import Engine

    from energy.domain.baseline_models import ModelKey
    from energy.domain.bayesian_models import BayesianModel, SamplingSettings
    from energy.ports.baseline_models import BaselineTrainer
    from energy.ports.bayesian_models import BayesianFit, BayesianTrainer


def _ml_trainer() -> BaselineTrainer:
    """The least-squares trainer, refitted on the same rows: it needs the ``analytics`` extra.

    Raises:
        ConfigurationError: if scikit-learn or statsmodels is not installed.
    """
    try:
        from energy.adapters.sklearn_baseline_trainer import (  # noqa: PLC0415
            SklearnBaselineTrainer,
        )
    except ImportError as exc:
        raise ConfigurationError(
            "Training needs scikit-learn and statsmodels: install the analytics extra",
            missing=exc.name,
        ) from exc
    return SklearnBaselineTrainer()


def _trainer() -> BayesianTrainer:
    """The PyMC trainer, imported only now: it needs the ``bayes`` extra.

    Raises:
        ConfigurationError: if PyMC, nutpie or ArviZ is not installed.
    """
    try:
        from energy.adapters.pymc_bayesian_trainer import (  # noqa: PLC0415
            PymcBayesianTrainer,
        )
    except ImportError as exc:
        raise ConfigurationError(
            "Training needs PyMC, nutpie and ArviZ: install the bayes extra",
            missing=exc.name,
        ) from exc
    return PymcBayesianTrainer()


def _store(models_dir: Path | None) -> FileBayesianModelStore:
    return FileBayesianModelStore(Path(models_dir or get_settings().data.bayes_models_dir))


def train_bayesian_models(
    keys: Sequence[ModelKey] | None = None,
    *,
    priors: str,
    sampling: SamplingSettings,
    sensitivity: bool = True,
    data_dir: Path | None = None,
    engine: Engine | None = None,
) -> list[BayesianFit]:
    """Train the Bayesian models; store nothing (see :func:`store_bayesian_models`).

    Args:
        keys: the models to train; all three when ``None``.
        priors: the prior set's name.
        sampling: the sampler and its settings.
        sensitivity: also fit the tight priors.
        data_dir: the folder of the energy workbooks; ``ENERGY_DATA_DIR`` when ``None``.
        engine: the database engine; the process-wide one when ``None``.

    Raises:
        ConfigurationError: if an extra is not installed, or the prior set is unknown.
        SourceUnavailableError: if a workbook cannot be read.
        DataQualityError: if a model has too few periods to be validated.
        DatabaseUnavailableError: if Gold's daily production cannot be read.
    """
    engine = engine or get_engine()
    folder = Path(data_dir or get_settings().data.energy_data_dir)
    service = BayesianModelService(
        _store(None),
        source=EnergyWorkbookSource(folder, PostgresDailyProduction(engine)),
        ml_trainer=_ml_trainer(),
        trainer=_trainer(),
    )
    try:
        return service.train(keys, priors=priors, sampling=sampling, sensitivity=sensitivity)
    except SQLAlchemyError as exc:
        raise DatabaseUnavailableError("The database could not be read") from exc


def store_bayesian_models(
    fits: Sequence[BayesianFit], *, models_dir: Path | None = None
) -> list[BayesianModel]:
    """Store trained models, superseding the ones in force, if every one converged.

    Raises:
        ConvergenceError: if any did not converge; nothing is stored.
    """
    return BayesianModelService(_store(models_dir)).store(fits)


def current_bayesian_models(*, models_dir: Path | None = None) -> list[BayesianModel]:
    """Return the Bayesian model in force of every key that was trained.

    Raises:
        PosteriorUnavailableError: if a model's files are missing or altered.
    """
    return BayesianModelService(_store(models_dir)).list_models()


__all__ = ["current_bayesian_models", "store_bayesian_models", "train_bayesian_models"]
