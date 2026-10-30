"""Draws the posterior of the Bayesian baseline models with PyMC, and judges them out of sample.

Layer: adapters

Responsibility:
    Implements :class:`~energy.ports.bayesian_models.BayesianTrainer`: the
    least-squares models of :mod:`energy.adapters.sklearn_baseline_trainer`,
    redone as Bayesian linear regressions (ADR 0013).

    - **The model**, on the standardised scale of the training window (energy
      and every numeric variable in standard deviations; a 0/1 variable as
      it is)::

          alpha ~ Normal(0, intercept_sd)
          beta_j ~ Normal(0, coefficient_sd)
          sigma ~ HalfNormal(sigma_scale)          (or HalfCauchy)
          kwh_std ~ Normal(alpha + x_std @ beta, sigma)

      The scales come from :data:`~energy.domain.bayesian_models.PRIOR_SETS`
      and are data of the compiled model, not constants: the sensitivity
      check swaps them without compiling again. The posterior is converted
      back to kWh per unit of each variable, with the intercept measured at
      the variables' references, so the equation reads as the least-squares
      one. Standardising is a change of units: the predictions are those of
      the least-squares pipeline's centring, and only the scale the priors
      are written on depends on it.
    - **Validation** repeats ``TimeSeriesSplit(n_splits=<validation periods>,
      test_size=1, max_train_size=<window>)`` exactly: a fresh posterior per
      fold, standardised on the fold's own training rows, forecasts the next
      period. The folds are computed here without scikit-learn and checked
      against the periods the least-squares model validated on. The one-step
      forecast is the posterior predictive mean; its 94 % and 90 % intervals
      are quantiles of the predictive draws. Every figure of the
      least-squares models is computed the same way.
    - **The final fit** is the same model on the latest window. From it come
      the parameters' posteriors, the thinned draws the API serves, LOO and
      WAIC, the posterior predictive check and the residuals' autocorrelation.
      With ``sensitivity_priors``, the final window is fitted again with them.
    - **Sampling** is NUTS, four chains, a fixed seed, on one process. The
      default is nutpie: PyTensor finds no C compiler on Windows and would
      fall back to slow Python code, and nutpie compiles a model once and
      then swaps a fold's data without compiling again (about 0.2 s a fold).
      ``SamplerName.PYMC`` uses PyMC's own NUTS with ``cores=1`` instead:
      several processes on Windows start each chain by re-importing the
      program. Each fit's seed is the settings' seed plus the fit's number.
    - **Convergence** is measured, never forced: R-hat, bulk and tail ESS and
      divergences of every fit are returned, and the caller refuses to store
      a model that failed (:class:`~energy.domain.exceptions.ConvergenceError`).
    - **The audit copy** is one NetCDF file (``write_audit``): the final fit's
      posterior with its chains and sample statistics, the prior, the
      log-likelihood, the posterior predictive draws, the observed data, the
      validation (with each fold's predictive draws and diagnostics) and the
      sensitivity fit, with the priors, settings, scaling and least-squares
      coefficients as attributes.

    This is the only module that imports PyMC, nutpie or ArviZ (the ``bayes``
    extra). The flow imports it when it trains; the API never.

Depends on:
    ``energy.domain``, ``energy.ports``, ``numpy``, ``pandas``, ``scipy``,
    ``xarray``, ``pymc``, ``nutpie``, ``arviz``.
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Final

import arviz as az
import numpy as np
import nutpie
import pandas as pd
import pymc as pm
import xarray as xr
from scipy import special, stats

from energy.domain.baseline_models import (
    INTERCEPT,
    FeatureKind,
    FeatureRange,
    ModelMetrics,
    periods_between,
)
from energy.domain.bayesian_models import (
    CREDIBLE_MASS,
    ML_BAND_MASS,
    SERVED_DRAWS,
    SIGMA,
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
    SamplerName,
    Scaling,
    Sensitivity,
    SensitivityItem,
    SigmaFamily,
    Timings,
)
from energy.domain.exceptions import DataQualityError
from energy.ports.bayesian_models import BayesianFit

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import date
    from pathlib import Path

    from energy.domain.baseline_models import BaselineModel, ModelSpec
    from energy.domain.bayesian_models import PriorSet, SamplingSettings
    from energy.ports.baseline_models import TrainingRow

#: z of a two-sided 90 % band, as the least-squares trainer uses it.
Z90: Final = 1.6448536269514722
#: Training rows a fold needs beyond its variables, as the least-squares trainer asks.
MIN_EXTRA_ROWS: Final = 3
#: The parameters whose convergence is judged.
PARAMETERS: Final = ("alpha", "beta", "sigma")
#: Points of a parameter's density curve.
DENSITY_POINTS: Final = 60
#: Replicated data sets drawn into the histogram band of the predictive check.
PPC_DENSITY_DRAWS: Final = 500
#: The quantiles of the predictive check's bands: a central 94 %.
PPC_LOW: Final = (1 - CREDIBLE_MASS) / 2
PPC_HIGH: Final = 1 - PPC_LOW
#: The most autocorrelation lags kept.
MAX_ACF_LAGS: Final = 14
#: Ljung-Box sums over min(10, n / 5) lags.
LJUNG_BOX_MAX_LAGS: Final = 10


@dataclass(frozen=True, slots=True)
class _Window:
    """One training window, standardised: the arrays a fit needs, and how to undo the scaling."""

    x: np.ndarray
    y: np.ndarray
    y_mean: float
    y_sd: float
    means: np.ndarray
    sds: np.ndarray
    numeric: np.ndarray

    def standardise(self, raw: np.ndarray) -> np.ndarray:
        """Raw variables in the window's units (0/1 variables are left as they are)."""
        return np.where(self.numeric, (raw - self.means) / self.sds, raw)


def _window(spec: ModelSpec, frame: pd.DataFrame) -> _Window:
    """Standardise one training window on its own rows.

    Raises:
        DataQualityError: if the energy never varied over the window.
    """
    raw = frame[list(spec.feature_names)].to_numpy(dtype=float)
    target = frame[spec.target].to_numpy(dtype=float)
    y_sd = float(np.std(target, ddof=1))
    if not y_sd > 0:
        raise DataQualityError("The energy did not vary over the window", model_key=spec.key.value)
    numeric = np.array([feature.kind is FeatureKind.NUMERIC for feature in spec.features])
    means = np.where(numeric, raw.mean(axis=0), 0.0)
    sds = np.where(numeric, raw.std(axis=0, ddof=1), 1.0)
    sds = np.where(sds > 0, sds, 1.0)
    y_mean = float(target.mean())
    return _Window(
        x=np.where(numeric, (raw - means) / sds, raw),
        y=(target - y_mean) / y_sd,
        y_mean=y_mean,
        y_sd=y_sd,
        means=means,
        sds=sds,
        numeric=numeric,
    )


@dataclass(frozen=True, slots=True)
class _Posterior:
    """One fit's draws, on both scales, flattened over chains (chain-major)."""

    trace: Any
    alpha: np.ndarray
    beta: np.ndarray
    sigma: np.ndarray
    intercept_kwh: np.ndarray
    coefficients_kwh: np.ndarray
    sigma_kwh: np.ndarray
    diagnostics: Diagnostics


def _frame(rows: Sequence[TrainingRow], spec: ModelSpec) -> pd.DataFrame:
    """The rows as a frame indexed by period, the target last (as the least-squares trainer)."""
    frame = pd.DataFrame(
        [{name: row.features[name] for name in spec.feature_names} for row in rows],
        index=pd.Index([row.period for row in rows], name="period"),
    )
    frame[spec.target] = [row.target for row in rows]
    return frame.sort_index()


def time_series_folds(
    n_rows: int, n_splits: int, max_train_size: int | None
) -> list[tuple[range, int]]:
    """The folds of ``TimeSeriesSplit(n_splits, test_size=1, max_train_size)``.

    The last ``n_splits`` rows are each a test row; a fold trains on the rows
    before it, the latest ``max_train_size`` of them when that is set.

    Returns:
        One ``(training rows, test row)`` per fold, oldest first.
    """
    folds = []
    for test in range(n_rows - n_splits, n_rows):
        start = 0 if max_train_size is None else max(0, test - max_train_size)
        folds.append((range(start, test), test))
    return folds


def _hdi(values: np.ndarray, mass: float) -> tuple[float, float]:
    """The narrowest interval holding ``mass`` of the values."""
    ordered = np.sort(values)
    inside = math.floor(mass * len(ordered))
    widths = ordered[inside:] - ordered[: len(ordered) - inside]
    low = int(np.argmin(widths))
    return float(ordered[low]), float(ordered[low + inside])


def _extremes(result: Any, *, largest: bool) -> float:
    """The largest or smallest number of an ArviZ result over every parameter."""
    node = result["posterior"] if "posterior" in getattr(result, "children", {}) else result
    dataset = node.to_dataset() if hasattr(node, "to_dataset") else node
    values = np.concatenate(
        [np.asarray(var.values, dtype=float).ravel() for var in dataset.data_vars.values()]
    )
    return float(np.nanmax(values) if largest else np.nanmin(values))


def _diagnostics(trace: Any) -> Diagnostics:
    """R-hat, bulk and tail ESS of the parameters, and the divergences after warm-up."""
    names = list(PARAMETERS)
    return Diagnostics(
        max_r_hat=_extremes(az.rhat(trace, var_names=names), largest=True),
        min_ess_bulk=_extremes(az.ess(trace, var_names=names, method="bulk"), largest=False),
        min_ess_tail=_extremes(az.ess(trace, var_names=names, method="tail"), largest=False),
        divergences=int(np.asarray(trace["sample_stats"]["diverging"].values).sum()),
    )


def _r2(actual: np.ndarray, predicted: np.ndarray) -> float:
    """1 - SSE / SST, as scikit-learn's ``r2_score``."""
    total = float(((actual - actual.mean()) ** 2).sum())
    return 1.0 - float(((actual - predicted) ** 2).sum()) / total


def _wape(actual: np.ndarray, predicted: np.ndarray) -> float:
    """Σ|error| / Σ|actual|, in %."""
    return float(100 * np.abs(actual - predicted).sum() / np.abs(actual).sum())


def _diebold_mariano_p(model_errors: np.ndarray, naive_errors: np.ndarray) -> float:
    """Two-sided p-value of the model against the naive forecast, squared loss.

    The one-sample t-test of the squared-error differences, as the
    least-squares trainer computes it with statsmodels.
    """
    difference = model_errors**2 - naive_errors**2
    if np.allclose(difference, difference[0]):
        return 1.0
    p_value = float(stats.ttest_1samp(difference, 0.0).pvalue)
    return p_value if math.isfinite(p_value) else 1.0


def _normal_pdf(x: np.ndarray, sd: float) -> np.ndarray:
    return np.exp(-0.5 * (x / sd) ** 2) / (sd * math.sqrt(2 * math.pi))


def _half_pdf(x: np.ndarray, scale: float, family: SigmaFamily) -> np.ndarray:
    """The density of sigma's prior, in kWh, at points ``x``."""
    if family is SigmaFamily.HALF_NORMAL:
        density = 2 * _normal_pdf(x, scale)
    else:
        density = 2 / (math.pi * scale * (1 + (x / scale) ** 2))
    return np.where(x >= 0, density, 0.0)


def _density(values: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """A smooth density of draws over their central range: a Gaussian kernel."""
    low, high = np.quantile(values, [0.001, 0.999])
    pad = 0.15 * (high - low) if high > low else 1.0
    grid = np.linspace(low - pad, high + pad, DENSITY_POINTS)
    kde = stats.gaussian_kde(values)
    return grid, kde(grid)


def _acf(series: np.ndarray, lags: int) -> np.ndarray:
    """The autocorrelation at lags 1..lags, as statsmodels' ``acf`` (biased denominator)."""
    centred = series - series.mean()
    denominator = float((centred**2).sum())
    return np.array(
        [float((centred[lag:] * centred[:-lag]).sum()) / denominator for lag in range(1, lags + 1)]
    )


class PymcBayesianTrainer:
    """Draws a Bayesian baseline model's posterior with NUTS, and validates it one step ahead."""

    def __init__(self) -> None:
        """Build the trainer; models are compiled once per spec, prior family and sampler."""
        self._compiled: dict[tuple[str, SigmaFamily, SamplerName], tuple[Any, Any]] = {}
        self._compile_seconds = 0.0

    # ------------------------------------------------------------------ model

    def _model(
        self, spec: ModelSpec, family: SigmaFamily, sampler: SamplerName, window: _Window
    ) -> tuple[Any, Any]:
        """The PyMC model of a spec, and its nutpie compilation when nutpie samples, built once."""
        key = (spec.key.value, family, sampler)
        if key in self._compiled:
            return self._compiled[key]
        started = time.perf_counter()
        with pm.Model() as model:
            x = pm.Data("x", window.x)
            y = pm.Data("y", window.y)
            intercept_sd = pm.Data("intercept_sd", 10.0)
            coefficient_sd = pm.Data("coefficient_sd", 10.0)
            sigma_scale = pm.Data("sigma_scale", 10.0)
            alpha = pm.Normal("alpha", 0.0, intercept_sd)
            beta = pm.Normal("beta", 0.0, coefficient_sd, shape=len(spec.features))
            if family is SigmaFamily.HALF_NORMAL:
                sigma = pm.HalfNormal("sigma", sigma=sigma_scale)
            else:
                sigma = pm.HalfCauchy("sigma", beta=sigma_scale)
            pm.Normal("obs", alpha + x @ beta, sigma, observed=y, shape=x.shape[0])
        compiled = nutpie.compile_pymc_model(model) if sampler is SamplerName.NUTPIE else None
        self._compile_seconds += time.perf_counter() - started
        self._compiled[key] = (model, compiled)
        return model, compiled

    @staticmethod
    def _data(window: _Window, priors: PriorSet) -> dict[str, Any]:
        return {
            "x": window.x,
            "y": window.y,
            "intercept_sd": priors.intercept_sd,
            "coefficient_sd": priors.coefficient_sd,
            "sigma_scale": priors.sigma_scale,
        }

    def _sample(
        self,
        spec: ModelSpec,
        window: _Window,
        priors: PriorSet,
        sampling: SamplingSettings,
        offset: int,
    ) -> tuple[Any, _Posterior]:
        """Draw one posterior, on one process; return the model it was drawn from too."""
        model, compiled = self._model(spec, priors.sigma_family, sampling.sampler, window)
        data = self._data(window, priors)
        seed = sampling.seed + offset
        with model:
            pm.set_data(data)
        if sampling.sampler is SamplerName.NUTPIE:
            trace = nutpie.sample(
                compiled.with_data(**data),
                draws=sampling.draws,
                tune=sampling.tune,
                chains=sampling.chains,
                seed=seed,
                cores=1,
                progress_bar=False,
            )
        else:
            with model:
                trace = pm.sample(
                    draws=sampling.draws,
                    tune=sampling.tune,
                    chains=sampling.chains,
                    cores=1,
                    random_seed=seed,
                    nuts_sampler="pymc",
                    progressbar=False,
                    compute_convergence_checks=False,
                )
        posterior = trace["posterior"]
        alpha = np.asarray(posterior["alpha"].values, dtype=float).reshape(-1)
        beta = np.asarray(posterior["beta"].values, dtype=float).reshape(alpha.size, -1)
        sigma = np.asarray(posterior["sigma"].values, dtype=float).reshape(-1)
        intercept_kwh, coefficients_kwh, sigma_kwh = self._to_kwh(spec, window, alpha, beta, sigma)
        return model, _Posterior(
            trace=trace,
            alpha=alpha,
            beta=beta,
            sigma=sigma,
            intercept_kwh=intercept_kwh,
            coefficients_kwh=coefficients_kwh,
            sigma_kwh=sigma_kwh,
            diagnostics=_diagnostics(trace),
        )

    @staticmethod
    def _to_kwh(
        spec: ModelSpec, window: _Window, alpha: np.ndarray, beta: np.ndarray, sigma: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Standardised draws as kWh: the intercept at the references, kWh per unit, sigma.

        kwh = y_mean + y_sd * (alpha + sum_j beta_j * (x_j - mean_j) / sd_j),
        so a coefficient is beta_j * y_sd / sd_j, and the intercept with every
        variable at its reference adds coefficient_j * (reference_j - mean_j).
        """
        coefficients = beta * window.y_sd / window.sds
        references = np.array([feature.reference or 0.0 for feature in spec.features])
        intercept = window.y_mean + window.y_sd * alpha + coefficients @ (references - window.means)
        return intercept, coefficients, sigma * window.y_sd

    @staticmethod
    def _predict(window: _Window, posterior: _Posterior, raw: np.ndarray) -> np.ndarray:
        """The line's value in kWh for each draw (columns) at each row of raw variables."""
        line = posterior.alpha[None, :] + window.standardise(raw) @ posterior.beta.T
        kwh: np.ndarray = window.y_mean + window.y_sd * line
        return kwh

    # ------------------------------------------------------------------ fit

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
        """Draw the posterior on the latest window, validated with the least-squares folds.

        Raises:
            DataQualityError: if there are too few rows for the validation, or
                the folds are not the periods the least-squares model validated on.
        """
        self._compile_seconds = 0.0
        frame = _frame(rows, spec)
        features = list(spec.feature_names)
        needed = spec.validation_periods + len(features) + MIN_EXTRA_ROWS
        if len(frame) < needed:
            raise DataQualityError(
                "Too few periods to train and validate the model",
                model_key=spec.key.value,
                periods=len(frame),
                needed=needed,
            )
        periods: list[date] = list(frame.index)
        folds = time_series_folds(len(frame), spec.validation_periods, spec.training_window)
        ml_tested = [point.period for point in ml_model.history if point.predicted is not None]
        if [periods[test] for _, test in folds] != ml_tested:
            raise DataQualityError(
                "The validation folds are not the least-squares model's",
                model_key=spec.key.value,
            )

        rng = np.random.default_rng(sampling.seed)
        n_draws = sampling.chains * sampling.draws
        fold_noise = rng.standard_normal(n_draws)

        started = time.perf_counter()
        validation = self._validate(spec, frame, folds, priors, sampling, fold_noise)
        folds_seconds = time.perf_counter() - started - self._compile_seconds

        window = frame if spec.training_window is None else frame.iloc[-spec.training_window :]
        standardised = _window(spec, window)
        compile_before = self._compile_seconds
        started = time.perf_counter()
        model, final = self._sample(spec, standardised, priors, sampling, offset=len(folds))
        # The model still holds the final window's data, set by _sample. A trace
        # from nutpie carries no copy of that data, so PyMC cannot tell that it
        # is unchanged: the parameters are frozen at their posterior draws by name.
        with model:
            log_likelihood = pm.compute_log_likelihood(
                final.trace, model=model, progressbar=False, extend_inferencedata=False
            )
            predictive = pm.sample_posterior_predictive(
                final.trace,
                random_seed=sampling.seed,
                progressbar=False,
                freeze_vars=list(PARAMETERS),
            )
            prior = pm.sample_prior_predictive(draws=n_draws, random_seed=sampling.seed)
        final_seconds = time.perf_counter() - started - (self._compile_seconds - compile_before)

        sensitivity, tight, sensitivity_seconds = None, None, 0.0
        if sensitivity_priors is not None:
            started = time.perf_counter()
            _, tight = self._sample(
                spec, standardised, sensitivity_priors, sampling, offset=len(folds) + 1
            )
            sensitivity_seconds = time.perf_counter() - started
            sensitivity = self._sensitivity(spec, final, tight, sensitivity_priors)

        model_result = self._assemble(
            spec,
            frame=frame,
            window=window,
            standardised=standardised,
            final=final,
            validation=validation,
            log_likelihood=log_likelihood,
            predictive=predictive,
            priors=priors,
            sampling=sampling,
            ml_model=ml_model,
            sensitivity=sensitivity,
            timings=Timings(
                compile_seconds=self._compile_seconds,
                folds_seconds=folds_seconds,
                final_seconds=final_seconds,
                sensitivity_seconds=sensitivity_seconds,
            ),
        )
        audit = self._audit(
            spec,
            window=window,
            standardised=standardised,
            final=final,
            log_likelihood=log_likelihood,
            predictive=predictive,
            prior=prior,
            validation=validation,
            tight=tight,
            model=model_result,
        )
        return BayesianFit(model=model_result, write_audit=lambda path: _write(audit, path))

    def _validate(
        self,
        spec: ModelSpec,
        frame: pd.DataFrame,
        folds: list[tuple[range, int]],
        priors: PriorSet,
        sampling: SamplingSettings,
        noise: np.ndarray,
    ) -> dict[str, Any]:
        """One fresh posterior per fold: its one-step forecast, intervals and fit."""
        features = list(spec.feature_names)
        rows: list[dict[str, Any]] = []
        draws: list[np.ndarray] = []
        diagnostics: list[Diagnostics] = []
        r2s, wapes = [], []
        for number, (train_rows, test) in enumerate(folds):
            train = frame.iloc[list(train_rows)]
            window = _window(spec, train)
            _, posterior = self._sample(spec, window, priors, sampling, offset=number)
            diagnostics.append(posterior.diagnostics)
            fitted = self._predict(window, posterior, train[features].to_numpy(dtype=float)).mean(
                axis=1
            )
            actual_train = train[spec.target].to_numpy(dtype=float)
            r2s.append(_r2(actual_train, fitted))
            wapes.append(_wape(actual_train, fitted))
            raw = frame.iloc[[test]][features].to_numpy(dtype=float)
            line = self._predict(window, posterior, raw)[0]
            predictive = line + posterior.sigma_kwh * noise[: line.size]
            low94, high94 = np.quantile(predictive, [PPC_LOW, PPC_HIGH])
            tail90 = (1 - ML_BAND_MASS) / 2
            low90, high90 = np.quantile(predictive, [tail90, 1 - tail90])
            rows.append(
                {
                    "period": frame.index[test],
                    "actual": float(frame[spec.target].iloc[test]),
                    "predicted": float(line.mean()),
                    "low_94": float(low94),
                    "high_94": float(high94),
                    "low_90": float(low90),
                    "high_90": float(high90),
                    "naive": float(train[spec.target].iloc[-1]),
                }
            )
            draws.append(predictive)
        return {
            "rows": pd.DataFrame(rows).set_index("period"),
            "draws": np.vstack(draws),
            "diagnostics": diagnostics,
            "train_r2": float(np.mean(r2s)),
            "train_wape": float(np.mean(wapes)),
        }

    # ------------------------------------------------------------------ summaries

    @staticmethod
    def _parameter(
        name: str,
        draws: np.ndarray,
        ols: float | None,
        prior_sd: float | None = None,
        prior_family: SigmaFamily | None = None,
    ) -> ParameterPosterior:
        grid, density = _density(draws)
        low, high = _hdi(draws, CREDIBLE_MASS)
        prior_density = None
        if prior_sd is not None:
            values = (
                _normal_pdf(grid, prior_sd)
                if prior_family is None
                else _half_pdf(grid, prior_sd, prior_family)
            )
            prior_density = Density(tuple(grid.tolist()), tuple(values.tolist()))
        return ParameterPosterior(
            name=name,
            mean=float(draws.mean()),
            median=float(np.median(draws)),
            sd=float(draws.std(ddof=1)),
            hdi_low=low,
            hdi_high=high,
            prob_positive=float((draws > 0).mean()),
            ols=ols,
            density=Density(tuple(grid.tolist()), tuple(density.tolist())),
            prior_density=prior_density,
            prior_sd=prior_sd,
        )

    @staticmethod
    def _ols_sigma(spec: ModelSpec, window: pd.DataFrame, ml_model: BaselineModel) -> float:
        """The least-squares residual standard deviation on the window, sqrt(SSE / (n - p))."""
        fitted = np.full(len(window), ml_model.intercept_at_reference)
        for feature, coefficient in zip(spec.features, ml_model.coefficients, strict=True):
            fitted += coefficient.value * (
                window[feature.name].to_numpy(dtype=float) - (feature.reference or 0.0)
            )
        residuals = window[spec.target].to_numpy(dtype=float) - fitted
        dof = len(window) - len(spec.features) - 1
        return float(math.sqrt(float((residuals**2).sum()) / dof))

    @staticmethod
    def _loo(trace: Any, log_likelihood: Any) -> LooResult:
        tree = xr.DataTree.from_dict(
            {"posterior": trace["posterior"].to_dataset(), "log_likelihood": log_likelihood}
        )
        loo = az.loo(tree, pointwise=True)
        k = np.asarray(loo.pareto_k, dtype=float).ravel()
        threshold = float(loo.good_k)
        matrix = np.asarray(log_likelihood["obs"].values, dtype=float)
        matrix = matrix.reshape(-1, matrix.shape[-1])
        lppd = special.logsumexp(matrix, axis=0) - math.log(matrix.shape[0])
        p_waic = matrix.var(axis=0, ddof=1)
        pointwise = lppd - p_waic
        return LooResult(
            elpd_loo=float(loo.elpd),
            se_loo=float(loo.se),
            p_loo=float(loo.p),
            pareto_k_threshold=threshold,
            pareto_k_good=int((k <= threshold).sum()),
            pareto_k_bad=int(((k > threshold) & (k <= 1)).sum()),
            pareto_k_very_bad=int((k > 1).sum()),
            max_pareto_k=float(k.max()),
            elpd_waic=float(pointwise.sum()),
            se_waic=float(math.sqrt(len(pointwise) * pointwise.var(ddof=1))),
            p_waic=float(p_waic.sum()),
        )

    @staticmethod
    def _ppc(observed: np.ndarray, replicated: np.ndarray, seed: int) -> PosteriorPredictiveCheck:
        """Statistics and histogram of the data against replicated data sets (rows)."""
        observed_statistics = {
            "mean": float(observed.mean()),
            "sd": float(observed.std(ddof=1)),
            "min": float(observed.min()),
            "max": float(observed.max()),
        }
        replicated_statistics = {
            "mean": replicated.mean(axis=1),
            "sd": replicated.std(axis=1, ddof=1),
            "min": replicated.min(axis=1),
            "max": replicated.max(axis=1),
        }
        statistics_ = []
        for name, value in observed_statistics.items():
            reps = replicated_statistics[name]
            low, high = np.quantile(reps, [PPC_LOW, PPC_HIGH])
            statistics_.append(
                PpcStatistic(
                    name=name,
                    observed=value,
                    replicated_mean=float(reps.mean()),
                    replicated_low=float(low),
                    replicated_high=float(high),
                    p_value=float((reps >= value).mean()),
                )
            )
        picked = np.random.default_rng(seed).choice(
            replicated.shape[0], size=min(PPC_DENSITY_DRAWS, replicated.shape[0]), replace=False
        )
        sample = replicated[picked]
        low_edge = min(float(observed.min()), float(np.quantile(sample, 0.005)))
        high_edge = max(float(observed.max()), float(np.quantile(sample, 0.995)))
        bins = int(min(30, max(10, round(math.sqrt(observed.size)))))
        edges = np.linspace(low_edge, high_edge, bins + 1)
        observed_density, _ = np.histogram(observed, bins=edges, density=True)
        reps_density = np.array([np.histogram(row, bins=edges, density=True)[0] for row in sample])
        centres = (edges[:-1] + edges[1:]) / 2
        return PosteriorPredictiveCheck(
            statistics=tuple(statistics_),
            density=PpcDensity(
                x=tuple(centres.tolist()),
                observed=tuple(observed_density.tolist()),
                replicated_mean=tuple(reps_density.mean(axis=0).tolist()),
                replicated_low=tuple(np.quantile(reps_density, PPC_LOW, axis=0).tolist()),
                replicated_high=tuple(np.quantile(reps_density, PPC_HIGH, axis=0).tolist()),
            ),
        )

    @staticmethod
    def _residuals(periods: Sequence[date], residuals: np.ndarray) -> ResidualCheck:
        """Autocorrelation of the residuals, and the Ljung-Box test of independence.

        The residuals are taken in the order of their periods; a period
        without data is skipped, not filled.
        """
        n = residuals.size
        lags = min(MAX_ACF_LAGS, n // 3)
        acf = _acf(residuals, lags)
        box_lags = max(1, min(LJUNG_BOX_MAX_LAGS, n // 5))
        q = n * (n + 2) * float(sum(acf[k - 1] ** 2 / (n - k) for k in range(1, box_lags + 1)))
        return ResidualCheck(
            periods=tuple(periods),
            residuals=tuple(residuals.tolist()),
            acf=tuple(acf.tolist()),
            band=1.96 / math.sqrt(n),
            ljung_box_lags=box_lags,
            ljung_box_stat=q,
            ljung_box_p=float(stats.chi2.sf(q, box_lags)),
        )

    @staticmethod
    def _sensitivity(
        spec: ModelSpec, diffuse: _Posterior, tight: _Posterior, priors: PriorSet
    ) -> Sensitivity:
        columns = [
            (INTERCEPT, diffuse.intercept_kwh, tight.intercept_kwh),
            *(
                (feature.name, diffuse.coefficients_kwh[:, j], tight.coefficients_kwh[:, j])
                for j, feature in enumerate(spec.features)
            ),
            (SIGMA, diffuse.sigma_kwh, tight.sigma_kwh),
        ]
        items = []
        for name, wide, narrow in columns:
            sd = float(wide.std(ddof=1))
            wide_low, wide_high = _hdi(wide, CREDIBLE_MASS)
            narrow_low, narrow_high = _hdi(narrow, CREDIBLE_MASS)
            items.append(
                SensitivityItem(
                    name=name,
                    diffuse_mean=float(wide.mean()),
                    tight_mean=float(narrow.mean()),
                    diffuse_sd=sd,
                    shift_in_sd=abs(float(narrow.mean()) - float(wide.mean())) / sd,
                    width_ratio=(narrow_high - narrow_low) / (wide_high - wide_low),
                )
            )
        return Sensitivity(priors=priors, items=tuple(items), diagnostics=tight.diagnostics)

    def _assemble(
        self,
        spec: ModelSpec,
        *,
        frame: pd.DataFrame,
        window: pd.DataFrame,
        standardised: _Window,
        final: _Posterior,
        validation: dict[str, Any],
        log_likelihood: Any,
        predictive: Any,
        priors: PriorSet,
        sampling: SamplingSettings,
        ml_model: BaselineModel,
        sensitivity: Sensitivity | None,
        timings: Timings,
    ) -> BayesianModel:
        features = list(spec.feature_names)
        tested = validation["rows"]
        actual = tested["actual"].to_numpy()
        predicted = tested["predicted"].to_numpy()
        naive = tested["naive"].to_numpy()
        errors, naive_errors = actual - predicted, actual - naive
        naive_mae = float(np.abs(naive_errors).mean())
        if naive_mae == 0:
            raise DataQualityError(
                "The naive forecast is exact over the validation: nothing to compare",
                model_key=spec.key.value,
            )
        mae = float(np.abs(errors).mean())
        point = ModelMetrics(
            train_r2=validation["train_r2"],
            train_wape=validation["train_wape"],
            validation_r2=_r2(actual, predicted),
            validation_mae=mae,
            validation_wape=_wape(actual, predicted),
            validation_mase=mae / naive_mae,
            naive_wape=_wape(actual, naive),
            diebold_mariano_p=_diebold_mariano_p(errors, naive_errors),
            alert_band=float(Z90 * errors.std(ddof=1)),
            validation_periods=len(tested),
        )
        ml_by_period = {point.period: point for point in ml_model.history}
        ml_predicted = np.array(
            [ml_by_period[period].predicted for period in tested.index], dtype=float
        )

        def inside(low: np.ndarray, high: np.ndarray) -> float:
            return float(((actual >= low) & (actual <= high)).mean())

        metrics = BayesMetrics(
            point=point,
            coverage_94=inside(tested["low_94"].to_numpy(), tested["high_94"].to_numpy()),
            coverage_90=inside(tested["low_90"].to_numpy(), tested["high_90"].to_numpy()),
            mean_width_94=float((tested["high_94"] - tested["low_94"]).mean()),
            mean_width_90=float((tested["high_90"] - tested["low_90"]).mean()),
            ml_coverage_90=float(
                (np.abs(actual - ml_predicted) <= ml_model.metrics.alert_band).mean()
            ),
        )

        family = priors.sigma_family
        intercept = self._parameter(INTERCEPT, final.intercept_kwh, ml_model.intercept_at_reference)
        coefficients = tuple(
            self._parameter(
                feature.name,
                final.coefficients_kwh[:, j],
                ml_model.coefficient(feature.name).value,
                prior_sd=priors.coefficient_sd * standardised.y_sd / float(standardised.sds[j]),
            )
            for j, feature in enumerate(spec.features)
        )
        sigma = self._parameter(
            SIGMA,
            final.sigma_kwh,
            self._ols_sigma(spec, window, ml_model),
            prior_sd=priors.sigma_scale * standardised.y_sd,
            prior_family=family,
        )

        served = np.linspace(0, final.intercept_kwh.size - 1, SERVED_DRAWS).round().astype(int)
        noise = np.random.default_rng(sampling.seed + 1).standard_normal(SERVED_DRAWS)
        draws = PosteriorDraws(
            intercept=tuple(final.intercept_kwh[served].tolist()),
            coefficients={
                name: tuple(final.coefficients_kwh[served, j].tolist())
                for j, name in enumerate(features)
            },
            sigma=tuple(final.sigma_kwh[served].tolist()),
            noise=tuple(noise.tolist()),
        )

        observed = window[spec.target].to_numpy(dtype=float)
        fitted = self._predict(standardised, final, window[features].to_numpy(dtype=float)).mean(
            axis=1
        )
        replicated = np.asarray(predictive["posterior_predictive"]["obs"].values, dtype=float)
        replicated = (
            replicated.reshape(-1, replicated.shape[-1]) * standardised.y_sd + standardised.y_mean
        )

        tested_rows = dict(tested.iterrows())
        history = []
        for period, record in zip(frame.index, frame.to_dict("records"), strict=True):
            row = tested_rows.get(period)
            history.append(
                BayesHistoryPoint(
                    period=period,
                    actual=float(record[spec.target]),
                    inputs={name: float(record[name]) for name in features},
                    predicted=None if row is None else float(row["predicted"]),
                    low_94=None if row is None else float(row["low_94"]),
                    high_94=None if row is None else float(row["high_94"]),
                    low_90=None if row is None else float(row["low_90"]),
                    high_90=None if row is None else float(row["high_90"]),
                    ml_predicted=ml_by_period[period].predicted if period in ml_by_period else None,
                    naive=None if row is None else float(row["naive"]),
                )
            )
        fold_periods = list(tested.index)
        start, end = window.index.min(), window.index.max()
        return BayesianModel(
            spec=spec,
            priors=priors,
            sampling=sampling,
            intercept=intercept,
            coefficients=coefficients,
            sigma=sigma,
            metrics=metrics,
            ml_metrics=ml_model.metrics,
            diagnostics=final.diagnostics,
            fold_diagnostics=Diagnostics.worst(validation["diagnostics"]),
            failed_folds=tuple(
                period
                for period, item in zip(fold_periods, validation["diagnostics"], strict=True)
                if not item.passed
            ),
            history=tuple(history),
            ranges=tuple(
                FeatureRange(name, float(window[name].min()), float(window[name].max()))
                for name in features
            ),
            training_start=start,
            training_end=end,
            n_training=len(window),
            coverage=len(window) / periods_between(start, end, spec.granularity),
            scaling=Scaling(
                target_mean=standardised.y_mean,
                target_sd=standardised.y_sd,
                feature_means={
                    name: float(standardised.means[j])
                    for j, name in enumerate(features)
                    if standardised.numeric[j]
                },
                feature_sds={
                    name: float(standardised.sds[j])
                    for j, name in enumerate(features)
                    if standardised.numeric[j]
                },
            ),
            loo=self._loo(final.trace, log_likelihood),
            ppc=self._ppc(observed, replicated, sampling.seed),
            residuals=self._residuals(list(window.index), observed - fitted),
            sensitivity=sensitivity,
            draws=draws,
            timings=timings,
        )

    # ------------------------------------------------------------------ audit

    @staticmethod
    def _audit(
        spec: ModelSpec,
        *,
        window: pd.DataFrame,
        standardised: _Window,
        final: _Posterior,
        log_likelihood: Any,
        predictive: Any,
        prior: Any,
        validation: dict[str, Any],
        tight: _Posterior | None,
        model: BayesianModel,
    ) -> xr.DataTree:
        """The full posterior as one tree of groups, ready for NetCDF."""
        features = list(spec.feature_names)
        periods = pd.DatetimeIndex(pd.to_datetime(list(window.index)), name="period")
        rename_beta = {"beta_dim_0": "feature"}
        rename_obs = {"obs_dim_0": "period"}

        def with_kwh(dataset: xr.Dataset, posterior: _Posterior | None) -> xr.Dataset:
            dataset = dataset.rename({k: v for k, v in rename_beta.items() if k in dataset.dims})
            dataset = dataset.assign_coords(feature=features)
            if posterior is None:
                alpha = dataset["alpha"].values.reshape(-1)
                beta = dataset["beta"].values.reshape(alpha.size, -1)
                sigma = dataset["sigma"].values.reshape(-1)
                intercept, coefficients, sigma_kwh = PymcBayesianTrainer._to_kwh(
                    spec, standardised, alpha, beta, sigma
                )
            else:
                intercept, coefficients, sigma_kwh = (
                    posterior.intercept_kwh,
                    posterior.coefficients_kwh,
                    posterior.sigma_kwh,
                )
            shape = dataset["alpha"].shape
            return dataset.assign(
                intercept_kwh=(("chain", "draw"), intercept.reshape(shape)),
                coefficient_kwh=(("chain", "draw", "feature"), coefficients.reshape(*shape, -1)),
                sigma_kwh=(("chain", "draw"), sigma_kwh.reshape(shape)),
            )

        def stats_of(trace: Any) -> xr.Dataset:
            dataset: xr.Dataset = trace["sample_stats"].to_dataset()
            return dataset.drop_vars(
                [name for name, var in dataset.data_vars.items() if var.dtype == object]
            )

        def by_period(dataset: xr.Dataset) -> xr.Dataset:
            dataset = dataset.rename({k: v for k, v in rename_obs.items() if k in dataset.dims})
            return dataset.assign_coords(period=periods)

        replicated = predictive["posterior_predictive"].to_dataset()
        replicated = by_period(
            replicated.assign(kwh=replicated["obs"] * standardised.y_sd + standardised.y_mean)
        )
        prior_dataset = with_kwh(prior["prior"].to_dataset(), None)
        prior_predictive = by_period(prior["prior_predictive"].to_dataset())
        observed = xr.Dataset(
            {
                "obs": ("period", standardised.y),
                "kwh": ("period", window[spec.target].to_numpy(dtype=float)),
            },
            coords={"period": periods},
        )
        constant = xr.Dataset(
            {
                "x": (("period", "feature"), standardised.x),
                "x_raw": (("period", "feature"), window[features].to_numpy(dtype=float)),
            },
            coords={"period": periods, "feature": features},
        )
        tested = validation["rows"]
        fold_periods = pd.DatetimeIndex(pd.to_datetime(list(tested.index)), name="period")
        validation_dataset = xr.Dataset(
            {name: ("period", tested[name].to_numpy(dtype=float)) for name in tested.columns}
            | {
                "ml_predicted": (
                    "period",
                    np.array(
                        [
                            point.ml_predicted
                            for point in model.history
                            if point.predicted is not None
                        ],
                        dtype=float,
                    ),
                ),
                "predictive_kwh": (("period", "sample"), validation["draws"]),
                "max_r_hat": ("period", np.array([d.max_r_hat for d in validation["diagnostics"]])),
                "min_ess_bulk": (
                    "period",
                    np.array([d.min_ess_bulk for d in validation["diagnostics"]]),
                ),
                "min_ess_tail": (
                    "period",
                    np.array([d.min_ess_tail for d in validation["diagnostics"]]),
                ),
                "divergences": (
                    "period",
                    np.array([d.divergences for d in validation["diagnostics"]]),
                ),
            },
            coords={"period": fold_periods},
        )
        groups: dict[str, xr.Dataset] = {
            "posterior": with_kwh(final.trace["posterior"].to_dataset(), final),
            "sample_stats": stats_of(final.trace),
            "log_likelihood": by_period(log_likelihood),
            "posterior_predictive": replicated,
            "prior": prior_dataset,
            "prior_predictive": prior_predictive,
            "observed_data": observed,
            "constant_data": constant,
            "validation": validation_dataset,
        }
        if tight is not None:
            groups["sensitivity_posterior"] = with_kwh(tight.trace["posterior"].to_dataset(), tight)
            groups["sensitivity_sample_stats"] = stats_of(tight.trace)
        tree = xr.DataTree.from_dict(groups)
        ols = {INTERCEPT: model.intercept.ols} | {
            item.name: item.ols for item in model.coefficients
        }
        tree.attrs = {
            "model_key": spec.key.value,
            "target": spec.target,
            "unit": spec.unit,
            "features": json.dumps(features),
            "references": json.dumps({f.name: f.reference for f in spec.features}),
            "priors": json.dumps(asdict(model.priors)),
            "sensitivity_priors": json.dumps(
                asdict(model.sensitivity.priors) if model.sensitivity else None
            ),
            "sampling": json.dumps(asdict(model.sampling)),
            "scaling": json.dumps(asdict(model.scaling)),
            "ols": json.dumps(ols | {SIGMA: model.sigma.ols}),
            "credible_mass": CREDIBLE_MASS,
            "ml_band_mass": ML_BAND_MASS,
            "ml_alert_band": model.ml_metrics.alert_band,
        }
        return tree


def _write(tree: xr.DataTree, path: Path) -> None:
    """Write the audit tree as NetCDF-4 (HDF5), one group per part."""
    tree.to_netcdf(path, engine="h5netcdf")


__all__ = ["PymcBayesianTrainer", "time_series_folds"]
