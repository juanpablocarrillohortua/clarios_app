"""The Bayesian counterparts of the energy baseline models, and their forecasts (ADR 0013).

Layer: api

- ``GET /bayesian-models`` lists the models in force;
- ``GET /bayesian-models/{model_key}`` gives one in full: its priors and
  equation, every parameter's posterior with its density and its prior's, the
  convergence of every fit, its validation figures and coverage beside the
  least-squares model's, the posterior predictive check, LOO and WAIC, the
  residuals' autocorrelation, the sensitivity to the priors, and its history
  with the validation intervals;
- ``POST /bayesian-models/{model_key}/forecast`` forecasts the next period
  for the values a person enters, with its credible and predictive intervals
  and every term.

The models are trained on the host (``energy models bayes train``) and read
from their JSON summaries in ``BAYES_MODELS_DIR``, checked against the
SHA-256 of ``current.json``: an altered or missing file is a 503
``posterior_unavailable``. A forecast is arithmetic over the stored draws
(:func:`energy.domain.bayesian_models.forecast_from_draws`): nothing is
sampled here, and the api image has no PyMC, ArviZ or xarray.

Needs ``models:view``, which ``api/main.py`` attaches where it mounts this router.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, status

from energy.api.deps import BayesianModelServiceDep
from energy.api.schemas.requests import ForecastRequest
from energy.api.schemas.responses import (
    BayesComparisonCoefficientResponse,
    BayesComparisonResponse,
    BayesFeatureResponse,
    BayesForecastResponse,
    BayesHistoryPointResponse,
    BayesMetricsResponse,
    BayesModelDetailResponse,
    BayesModelSummaryResponse,
    BayesParameterResponse,
    ConvergenceResponse,
    CoverageCheckResponse,
    DiagnosticsResponse,
    DiagnosticThresholdsResponse,
    ErrorResponse,
    ForecastTermResponse,
    LooResponse,
    ModelMetricsResponse,
    PpcDensityResponse,
    PpcResponse,
    PpcStatisticResponse,
    PriorSetResponse,
    ResidualsResponse,
    SamplingResponse,
    ScalingResponse,
    SensitivityItemResponse,
    SensitivityResponse,
    TimingsResponse,
)
from energy.domain.baseline_models import default_inputs
from energy.domain.bayesian_models import (
    CREDIBLE_MASS,
    LJUNG_BOX_ALPHA,
    MAX_DIVERGENCES,
    MAX_R_HAT,
    MIN_ESS,
    ML_BAND_MASS,
    PPC_P_HIGH,
    PPC_P_LOW,
    SENSITIVITY_SHIFT_LIMIT,
    bayesian_equation,
)

if TYPE_CHECKING:
    from energy.domain.baseline_models import ModelMetrics
    from energy.domain.bayesian_models import (
        BayesForecast,
        BayesianModel,
        Diagnostics,
        ParameterPosterior,
        PriorSet,
    )

router = APIRouter(prefix="/bayesian-models", tags=["bayesian-models"])

_ERRORS: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorResponse, "description": "Unknown or never trained."},
    503: {
        "model": ErrorResponse,
        "description": "Its files are missing, or do not match the SHA-256 of their pointer.",
    },
}


def _trained_at(model: BayesianModel) -> datetime:
    """When a stored model was trained; a stored model always has the time."""
    if model.trained_at is None:  # pragma: no cover - the store always sets it
        msg = "a stored model has no training time"
        raise ValueError(msg)
    return model.trained_at


def _summary_fields(model: BayesianModel) -> dict[str, object]:
    spec = model.spec
    return {
        "key": spec.key.value,
        "area": spec.area,
        "granularity": spec.granularity.value,
        "target": spec.target,
        "unit": spec.unit,
        "trained_at": _trained_at(model),
        "training_start": model.training_start,
        "training_end": model.training_end,
        "n_training": model.n_training,
        "coverage": model.coverage,
        "validation_wape": model.metrics.point.validation_wape,
        "validation_mase": model.metrics.point.validation_mase,
        "converged": model.converged,
        "priors": model.priors.name,
        "sampler": model.sampling.sampler.value,
    }


def _summary(model: BayesianModel) -> BayesModelSummaryResponse:
    return BayesModelSummaryResponse.model_validate(_summary_fields(model))


def _diagnostics(item: Diagnostics) -> DiagnosticsResponse:
    return DiagnosticsResponse(
        max_r_hat=item.max_r_hat,
        min_ess_bulk=item.min_ess_bulk,
        min_ess_tail=item.min_ess_tail,
        divergences=item.divergences,
        r_hat_passed=item.r_hat_passed,
        ess_bulk_passed=item.ess_bulk_passed,
        ess_tail_passed=item.ess_tail_passed,
        divergences_passed=item.divergences_passed,
        passed=item.passed,
        failures=item.failures(),
    )


def _priors(item: PriorSet) -> PriorSetResponse:
    return PriorSetResponse(
        name=item.name,
        intercept_sd=item.intercept_sd,
        coefficient_sd=item.coefficient_sd,
        sigma_scale=item.sigma_scale,
        sigma_family=item.sigma_family.value,
        description=item.describe(),
    )


def _parameter(item: ParameterPosterior) -> BayesParameterResponse:
    return BayesParameterResponse.model_validate(item)


def _metrics(item: ModelMetrics) -> ModelMetricsResponse:
    return ModelMetricsResponse.model_validate(item)


def _sensitivity(model: BayesianModel) -> SensitivityResponse | None:
    item = model.sensitivity
    if item is None:
        return None
    return SensitivityResponse(
        priors=_priors(item.priors),
        items=[SensitivityItemResponse.model_validate(entry) for entry in item.items],
        diagnostics=_diagnostics(item.diagnostics),
        max_shift_in_sd=item.max_shift_in_sd,
        shift_limit=SENSITIVITY_SHIFT_LIMIT,
        data_dominated=item.data_dominated,
    )


def _comparison(model: BayesianModel) -> BayesComparisonResponse:
    parameters = (model.intercept, *model.coefficients, model.sigma)
    return BayesComparisonResponse(
        bayesian=_metrics(model.metrics.point),
        least_squares=_metrics(model.ml_metrics),
        bayesian_coverage_94=model.metrics.coverage_94,
        bayesian_coverage_90=model.metrics.coverage_90,
        least_squares_coverage_90=model.metrics.ml_coverage_90,
        coefficients=[
            BayesComparisonCoefficientResponse(
                name=item.name,
                bayesian_mean=item.mean,
                hdi_low=item.hdi_low,
                hdi_high=item.hdi_high,
                least_squares=item.ols,
            )
            for item in parameters
        ],
    )


def _detail(model: BayesianModel) -> BayesModelDetailResponse:
    defaults = default_inputs(model)
    features = []
    for feature, coefficient in zip(model.spec.features, model.coefficients, strict=True):
        span = model.range_of(feature.name)
        features.append(
            BayesFeatureResponse(
                name=feature.name,
                kind=feature.kind.value,
                entered=feature.entered,
                minimum=feature.minimum,
                maximum=feature.maximum,
                reference=feature.reference,
                training_minimum=span.minimum if span else None,
                training_maximum=span.maximum if span else None,
                default=defaults.get(feature.name),
                coefficient=_parameter(coefficient),
            )
        )
    residuals = model.residuals
    return BayesModelDetailResponse.model_validate(
        {
            **_summary_fields(model),
            "sources": list(model.spec.sources),
            "equation": bayesian_equation(model),
            "credible_mass": CREDIBLE_MASS,
            "ml_band_mass": ML_BAND_MASS,
            "prior_set": _priors(model.priors),
            "scaling": ScalingResponse.model_validate(model.scaling),
            "sampling": SamplingResponse(
                sampler=model.sampling.sampler.value,
                chains=model.sampling.chains,
                tune=model.sampling.tune,
                draws=model.sampling.draws,
                seed=model.sampling.seed,
            ),
            "intercept": _parameter(model.intercept),
            "features": features,
            "sigma": _parameter(model.sigma),
            "convergence": ConvergenceResponse(
                final=_diagnostics(model.diagnostics),
                worst_fold=_diagnostics(model.fold_diagnostics),
                failed_folds=list(model.failed_folds),
                thresholds=DiagnosticThresholdsResponse(
                    max_r_hat=MAX_R_HAT, min_ess=MIN_ESS, max_divergences=MAX_DIVERGENCES
                ),
            ),
            "metrics": BayesMetricsResponse(
                point=_metrics(model.metrics.point),
                coverage_94=model.metrics.coverage_94,
                coverage_90=model.metrics.coverage_90,
                mean_width_94=model.metrics.mean_width_94,
                mean_width_90=model.metrics.mean_width_90,
                ml_coverage_90=model.metrics.ml_coverage_90,
                coverage_checks=[
                    CoverageCheckResponse.model_validate(check)
                    for check in model.metrics.coverage_checks
                ],
            ),
            "comparison": _comparison(model),
            "ppc": PpcResponse(
                statistics=[
                    PpcStatisticResponse.model_validate(item) for item in model.ppc.statistics
                ],
                density=PpcDensityResponse.model_validate(model.ppc.density),
                p_low=PPC_P_LOW,
                p_high=PPC_P_HIGH,
            ),
            "loo": LooResponse.model_validate(model.loo),
            "residuals": ResidualsResponse(
                periods=list(residuals.periods),
                residuals=list(residuals.residuals),
                acf_lags=list(range(1, len(residuals.acf) + 1)),
                acf=list(residuals.acf),
                band=residuals.band,
                ljung_box_lags=residuals.ljung_box_lags,
                ljung_box_stat=residuals.ljung_box_stat,
                ljung_box_p=residuals.ljung_box_p,
                ljung_box_alpha=LJUNG_BOX_ALPHA,
                independent=residuals.independent,
            ),
            "sensitivity": _sensitivity(model),
            "timings": TimingsResponse.model_validate(model.timings),
            "audit_file": model.audit_file or "",
            "audit_sha256": model.audit_sha256 or "",
            "served_draws": model.draws.size,
            "next_period": model.next_period,
            "history": [BayesHistoryPointResponse.model_validate(point) for point in model.history],
        }
    )


def _forecast(model: BayesianModel, result: BayesForecast) -> BayesForecastResponse:
    return BayesForecastResponse(
        key=result.model_key.value,
        unit=model.spec.unit,
        period=result.period,
        prediction=result.prediction,
        median=result.median,
        credible_low=result.credible_low,
        credible_high=result.credible_high,
        low=result.low,
        high=result.high,
        low_90=result.low_90,
        high_90=result.high_90,
        interval_mass=CREDIBLE_MASS,
        draws=model.draws.size,
        intercept=result.intercept,
        terms=[ForecastTermResponse.model_validate(term) for term in result.terms],
        per_unit=result.per_unit,
        outside_training=list(result.outside_training),
    )


@router.get(
    "",
    summary="List the Bayesian baseline models in force",
    responses={503: _ERRORS[503]},
)
def list_bayesian_models(models: BayesianModelServiceDep) -> list[BayesModelSummaryResponse]:
    """List the Bayesian models that have been trained, in a fixed order.

    A model never trained is not listed. A plain function: the files are read
    in FastAPI's thread pool.

    Raises:
        PosteriorUnavailableError: if a model's files are missing or altered (HTTP 503).
    """
    return [_summary(model) for model in models.list_models()]


@router.get(
    "/{model_key}",
    summary="One Bayesian baseline model in full",
    responses=_ERRORS,
)
def get_bayesian_model(model_key: str, models: BayesianModelServiceDep) -> BayesModelDetailResponse:
    """Return a Bayesian model with everything its page and the notebook show.

    Raises:
        UnknownModelError: if no model has that key (HTTP 404).
        ModelNotTrainedError: if it was never trained (HTTP 404).
        PosteriorUnavailableError: if its files are missing or altered (HTTP 503).
    """
    return _detail(models.model(model_key))


@router.post(
    "/{model_key}/forecast",
    summary="Forecast a Bayesian model's next period from its stored draws",
    status_code=status.HTTP_200_OK,
    responses={
        **_ERRORS,
        422: {"model": ErrorResponse, "description": "A value is unknown, missing or invalid."},
    },
)
def forecast_bayesian_model(
    model_key: str, request: ForecastRequest, models: BayesianModelServiceDep
) -> BayesForecastResponse:
    """Forecast the next period from every stored posterior draw; nothing is sampled or stored.

    Raises:
        UnknownModelError: if no model has that key (HTTP 404).
        ModelNotTrainedError: if it was never trained (HTTP 404).
        PosteriorUnavailableError: if its files are missing or altered (HTTP 503).
        InvalidForecastInputError: if a value is unknown, missing or out of
            range (HTTP 422).
    """
    model = models.model(model_key)
    return _forecast(model, models.forecast(model_key, request.inputs))


__all__ = ["router"]
