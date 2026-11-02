"""The Bayesian counterparts of the energy baseline models, as plain data.

Layer: domain

Responsibility:
    The three baseline models (:data:`~energy.domain.baseline_models.SPECS`)
    are straight lines fitted by least squares: one number per coefficient.
    Their Bayesian counterparts (ADR 0013) have the same target, the same
    variables, the same training window and the same one-step validation, so
    the two can be compared fairly. What changes is what a coefficient *is*:

    - **Likelihood.** The energy of a period is Normal around the line:
      ``kwh ~ Normal(intercept + sum(coefficient * variable), sigma)``. This
      is the model least squares assumes, so with no prior the most likely
      line is exactly the least-squares one.
    - **Priors.** Before seeing the data, each parameter gets a distribution.
      They are written on the *standardised* scale (energy and every numeric
      variable measured in standard deviations of the training window; a 0/1
      variable kept as it is), so one set of numbers serves every model:
      intercept ~ Normal(0, 10), coefficient ~ Normal(0, 10), sigma ~
      HalfNormal(10). In kWh that is an intercept ~ Normal(mean kWh, 10 sd of
      kWh): ten times wider than anything the data shows. The priors are
      *diffuse*: they rule out nothing the data could support, so the data
      decide. The scales are taken from the data (an "autoscaled" prior, as
      rstanarm does), which :data:`PRIOR_SETS` and ADR 0013 say openly.
    - **Posterior.** Bayes' rule turns prior and likelihood into the
      distribution of every parameter given the data, which the sampler
      (NUTS) draws from. A coefficient is no longer "4.79 kWh per EQ" but a
      distribution of plausible values: its mean, its spread, and a 94 %
      credible interval (the narrowest range holding 94 % of it), read as
      "given these data and these priors, there is a 94 % probability that
      the coefficient lies here". A least-squares confidence interval says
      something else: how often the *procedure* would cover the true value.
    - **Prediction.** A forecast is computed for every posterior draw. The
      spread of the line's value is the uncertainty about the coefficients
      (the *credible* interval of the mean); adding the noise ``sigma`` of a
      single period gives the *predictive* interval, where the period's real
      energy should fall. The least-squares model has only one line and a
      band from its validation errors.

    Everything the API serves is here as plain data. Sampling is in the
    trainer adapter (PyMC, nutpie, ArviZ); the API evaluates a forecast from
    the stored draws (:class:`PosteriorDraws`) and never samples.

Never:
    Read files, or import a statistics or array library: a forecast is
    arithmetic over a thousand draws, done in plain Python.

Depends on:
    The standard library, ``energy.domain.baseline_models`` and
    ``energy.domain.exceptions``.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from energy.domain.baseline_models import (
    INTERCEPT,
    FeatureRange,
    Granularity,
    ModelKey,
    ModelMetrics,
    ModelSpec,
    Term,
    checked_inputs,
    next_period,
)
from energy.domain.exceptions import InvalidForecastInputError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date, datetime

#: The probability mass of the credible and predictive intervals.
CREDIBLE_MASS: Final = 0.94
#: The mass of the least-squares models' alert band, shown beside it for a like-for-like reading.
ML_BAND_MASS: Final = 0.90
#: How many posterior draws are kept for the API, evenly spaced over every chain.
SERVED_DRAWS: Final = 1000
#: The name of the noise parameter, wherever a parameter is named.
SIGMA: Final = "sigma"

#: Convergence: every chain must agree (R-hat), and the draws must be worth
#: this many independent ones (bulk and tail ESS), with no divergent transition.
MAX_R_HAT: Final = 1.01
MIN_ESS: Final = 400.0
MAX_DIVERGENCES: Final = 0

#: A coefficient whose mean moves by less than this many posterior standard
#: deviations between the diffuse and the tight priors is driven by the data.
SENSITIVITY_SHIFT_LIMIT: Final = 0.1

#: The posterior predictive check: a statistic whose Bayesian p falls outside
#: this range is one the model does not reproduce (2.5 % in each tail).
PPC_P_LOW: Final = 0.025
PPC_P_HIGH: Final = 0.975
#: The Ljung-Box test: below this p-value the residuals are autocorrelated.
LJUNG_BOX_ALPHA: Final = 0.05
#: Coverage: a share of validation periods inside an interval agrees with its
#: mass when it lies within this many binomial standard errors of it (95 %).
COVERAGE_Z: Final = 1.96


class Side(StrEnum):
    """Which way a check failed: the data's value below, or above, what was expected."""

    BELOW = "below"
    ABOVE = "above"


class SigmaFamily(StrEnum):
    """The distribution of the prior of ``sigma``, on the standardised scale."""

    HALF_NORMAL = "half_normal"
    HALF_CAUCHY = "half_cauchy"


class SamplerName(StrEnum):
    """The implementation of NUTS that draws from the posterior."""

    #: nutpie (Rust): needs no C compiler, and swaps a fold's data without recompiling.
    NUTPIE = "nutpie"
    #: PyMC's own NUTS, on one process: the fallback.
    PYMC = "pymc"


@dataclass(frozen=True, slots=True)
class PriorSet:
    """The priors of every model, on the standardised scale.

    On that scale the energy of the training window has mean 0 and standard
    deviation 1, and so has every numeric variable; a 0/1 variable is kept
    as it is. A standard deviation of 10 is therefore ten times the spread
    of the data.

    Attributes:
        name: the set's name (``diffuse``, ``tight``).
        intercept_sd: the intercept ~ Normal(0, ``intercept_sd``).
        coefficient_sd: each coefficient ~ Normal(0, ``coefficient_sd``).
        sigma_scale: sigma ~ HalfNormal(``sigma_scale``), or HalfCauchy(0,
            ``sigma_scale``).
        sigma_family: which of the two.
    """

    name: str
    intercept_sd: float
    coefficient_sd: float
    sigma_scale: float
    sigma_family: SigmaFamily = SigmaFamily.HALF_NORMAL

    def describe(self) -> str:
        """The priors in one line, for the command line and the summaries."""
        sigma = "HalfNormal" if self.sigma_family is SigmaFamily.HALF_NORMAL else "HalfCauchy"
        return (
            f"intercept ~ Normal(0, {self.intercept_sd:g}), "
            f"coefficient ~ Normal(0, {self.coefficient_sd:g}), "
            f"sigma ~ {sigma}({self.sigma_scale:g}), on the standardised scale"
        )


DIFFUSE: Final = "diffuse"
TIGHT: Final = "tight"

#: Every prior set, by name: the one place the priors are written. ``diffuse``
#: trains the models; ``tight`` (ten times narrower) is the sensitivity check.
PRIOR_SETS: Final[Mapping[str, PriorSet]] = MappingProxyType(
    {
        DIFFUSE: PriorSet(DIFFUSE, intercept_sd=10.0, coefficient_sd=10.0, sigma_scale=10.0),
        TIGHT: PriorSet(TIGHT, intercept_sd=1.0, coefficient_sd=1.0, sigma_scale=1.0),
    }
)


@dataclass(frozen=True, slots=True)
class SamplingSettings:
    """How the posterior is drawn: NUTS, four chains, a fixed seed.

    Attributes:
        sampler: nutpie, or PyMC's own NUTS.
        chains: independent chains, compared by R-hat.
        tune: warm-up steps per chain, discarded.
        draws: kept draws per chain.
        seed: the seed of the sampler and of the predictive noise.
    """

    sampler: SamplerName = SamplerName.NUTPIE
    chains: int = 4
    tune: int = 1000
    draws: int = 1000
    seed: int = 20261029


@dataclass(frozen=True, slots=True)
class Diagnostics:
    """Whether the chains converged, for one fit or the worst over several.

    Attributes:
        max_r_hat: the largest R-hat over every parameter (1 when the chains agree).
        min_ess_bulk: the smallest bulk effective sample size.
        min_ess_tail: the smallest tail effective sample size.
        divergences: divergent transitions after warm-up.
    """

    max_r_hat: float
    min_ess_bulk: float
    min_ess_tail: float
    divergences: int

    @property
    def r_hat_passed(self) -> bool:
        """Whether every chain agrees: R-hat at most :data:`MAX_R_HAT` (a NaN fails)."""
        return self.max_r_hat <= MAX_R_HAT

    @property
    def ess_bulk_passed(self) -> bool:
        """Whether the bulk ESS is at least :data:`MIN_ESS` (a NaN fails)."""
        return self.min_ess_bulk >= MIN_ESS

    @property
    def ess_tail_passed(self) -> bool:
        """Whether the tail ESS is at least :data:`MIN_ESS` (a NaN fails)."""
        return self.min_ess_tail >= MIN_ESS

    @property
    def divergences_passed(self) -> bool:
        """Whether there were at most :data:`MAX_DIVERGENCES` divergent transitions."""
        return self.divergences <= MAX_DIVERGENCES

    def failures(self) -> list[str]:
        """What failed, in words; empty when the fit converged."""
        failed = []
        if not self.r_hat_passed:
            failed.append(f"R-hat {self.max_r_hat:.3f} > {MAX_R_HAT}")
        if not self.ess_bulk_passed:
            failed.append(f"bulk ESS {self.min_ess_bulk:.0f} < {MIN_ESS:.0f}")
        if not self.ess_tail_passed:
            failed.append(f"tail ESS {self.min_ess_tail:.0f} < {MIN_ESS:.0f}")
        if not self.divergences_passed:
            failed.append(f"{self.divergences} divergences")
        return failed

    @property
    def passed(self) -> bool:
        """Whether every check passed."""
        return not self.failures()

    @staticmethod
    def worst(items: Sequence[Diagnostics]) -> Diagnostics:
        """The worst of several fits: largest R-hat, smallest ESS, every divergence."""
        return Diagnostics(
            max_r_hat=max(item.max_r_hat for item in items),
            min_ess_bulk=min(item.min_ess_bulk for item in items),
            min_ess_tail=min(item.min_ess_tail for item in items),
            divergences=sum(item.divergences for item in items),
        )


@dataclass(frozen=True, slots=True)
class Density:
    """A density drawn as a curve: values ``y`` at the points ``x``."""

    x: tuple[float, ...]
    y: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class ParameterPosterior:
    """What the posterior says about one parameter, in kWh units.

    Attributes:
        name: the variable it multiplies, :data:`INTERCEPT` or :data:`SIGMA`.
        mean: the posterior mean.
        median: the posterior median.
        sd: the posterior standard deviation.
        hdi_low: the lower end of the 94 % highest-density interval.
        hdi_high: its upper end.
        prob_positive: the posterior probability that the parameter is above zero.
        ols: the least-squares value of the same parameter, for comparison.
        density: the posterior's density.
        prior_density: the prior's density over the same points, or ``None``
            where the prior of the parameter is not one distribution in kWh
            (the intercept at the references combines several).
        prior_sd: the prior's standard deviation (scale, for sigma) in kWh
            units, or ``None`` with ``prior_density``.
    """

    name: str
    mean: float
    median: float
    sd: float
    hdi_low: float
    hdi_high: float
    prob_positive: float
    ols: float | None
    density: Density
    prior_density: Density | None = None
    prior_sd: float | None = None

    @property
    def excludes_zero(self) -> bool:
        """Whether zero lies outside the 94 % interval: the Bayesian "significant"."""
        return not self.hdi_low <= 0.0 <= self.hdi_high


@dataclass(frozen=True, slots=True)
class PpcStatistic:
    """One statistic of the data against the same statistic of replicated data.

    Attributes:
        name: ``mean``, ``sd``, ``min`` or ``max``.
        observed: its value on the real data.
        replicated_mean: its mean over the replicated data sets.
        replicated_low: the 3 % quantile over them.
        replicated_high: the 97 % quantile over them.
        p_value: the share of replicated data sets where it is at least the
            observed value. Near 0 or 1, the model misses that feature.
    """

    name: str
    observed: float
    replicated_mean: float
    replicated_low: float
    replicated_high: float
    p_value: float

    @property
    def side(self) -> Side | None:
        """Where the real value sits when the model misses it; ``None`` when it does not.

        A p below :data:`PPC_P_LOW` means almost every replicated data set has
        a smaller value: the real one is *above* what the model simulates. A p
        above :data:`PPC_P_HIGH` means the real value is *below* it.
        """
        if self.p_value < PPC_P_LOW:
            return Side.ABOVE
        if self.p_value > PPC_P_HIGH:
            return Side.BELOW
        return None

    @property
    def passed(self) -> bool:
        """Whether the model reproduces it: p within [:data:`PPC_P_LOW`, :data:`PPC_P_HIGH`]."""
        return self.side is None


@dataclass(frozen=True, slots=True)
class PpcDensity:
    """The histogram of the real data against the band of the replicated ones.

    Attributes:
        x: the centres of the bins, in kWh.
        observed: the real data's density in each bin.
        replicated_mean: the replicated data's mean density in each bin.
        replicated_low: its 3 % quantile.
        replicated_high: its 97 % quantile.
    """

    x: tuple[float, ...]
    observed: tuple[float, ...]
    replicated_mean: tuple[float, ...]
    replicated_low: tuple[float, ...]
    replicated_high: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class PosteriorPredictiveCheck:
    """Does data drawn from the fitted model look like the real data?"""

    statistics: tuple[PpcStatistic, ...]
    density: PpcDensity


@dataclass(frozen=True, slots=True)
class ResidualCheck:
    """The residuals over the training window, and how they follow one another.

    The likelihood assumes each period's error is independent of the last.
    When the residuals are autocorrelated, the posterior is narrower than the
    data justify, and the intervals cover less than they say.

    Attributes:
        periods: the periods of the training window, oldest first.
        residuals: real kWh minus the posterior mean of the line, per period.
        acf: the residuals' autocorrelation at lags 1, 2, ...
        band: 1.96 / sqrt(n): the autocorrelation an independent series
            would stay within at 95 %.
        ljung_box_lags: the lags the Ljung-Box test sums over.
        ljung_box_stat: its statistic Q.
        ljung_box_p: its p-value; small means the residuals are not independent.
    """

    periods: tuple[date, ...]
    residuals: tuple[float, ...]
    acf: tuple[float, ...]
    band: float
    ljung_box_lags: int
    ljung_box_stat: float
    ljung_box_p: float

    @property
    def independent(self) -> bool:
        """Whether Ljung-Box finds no autocorrelation: p at least :data:`LJUNG_BOX_ALPHA`."""
        return self.ljung_box_p >= LJUNG_BOX_ALPHA


@dataclass(frozen=True, slots=True)
class LooResult:
    """Out-of-sample fit estimated from the training data: LOO and WAIC.

    Both estimate how well the model would predict a period it had not seen,
    as the expected log predictive density (elpd; higher is better). On a
    time series they leave one period out but keep the later ones, so they
    measure fit, not forecasting: the one-step validation does that.

    Attributes:
        elpd_loo: PSIS-LOO's elpd.
        se_loo: its standard error.
        p_loo: the effective number of parameters it implies.
        pareto_k_threshold: the largest Pareto k at which a period's estimate
            is reliable; ArviZ derives it from the number of draws (about 0.7).
        pareto_k_good: periods with k at or below the threshold.
        pareto_k_bad: periods with threshold < k <= 1.
        pareto_k_very_bad: periods with k > 1.
        max_pareto_k: the largest k.
        elpd_waic: WAIC's elpd (ArviZ 1 dropped WAIC; it is computed from the
            same log-likelihood matrix).
        se_waic: its standard error.
        p_waic: its effective number of parameters.
    """

    elpd_loo: float
    se_loo: float
    p_loo: float
    pareto_k_threshold: float
    pareto_k_good: int
    pareto_k_bad: int
    pareto_k_very_bad: int
    max_pareto_k: float
    elpd_waic: float
    se_waic: float
    p_waic: float


@dataclass(frozen=True, slots=True)
class CoverageCheck:
    """Whether an interval's coverage agrees with its mass, given how many periods were judged.

    With ``n`` validation periods, the share of them inside a well-calibrated
    interval of mass ``m`` varies by about ``sqrt(m * (1 - m) / n)``; the
    check accepts a share within :data:`COVERAGE_Z` of those of ``m``
    (normal approximation of the binomial). It is two-sided: too low a share
    means the interval is too narrow, too high a share that it is too wide.

    Attributes:
        mass: the interval's nominal mass (0.94 or 0.90).
        share: the share of validation periods inside it.
        periods: how many validation periods were judged.
        low: the smallest share that agrees with the mass, at least 0.
        high: the largest, at most 1.
    """

    mass: float
    share: float
    periods: int
    low: float
    high: float

    @classmethod
    def of(cls, mass: float, share: float, periods: int) -> CoverageCheck:
        """The check of ``share`` against ``mass`` over ``periods`` validation periods.

        With no period judged there is no evidence either way: any share agrees.
        """
        if periods <= 0:
            return cls(mass, share, periods, 0.0, 1.0)
        reach = COVERAGE_Z * math.sqrt(mass * (1 - mass) / periods)
        return cls(mass, share, periods, max(0.0, mass - reach), min(1.0, mass + reach))

    @property
    def side(self) -> Side | None:
        """``BELOW`` when it covers too little (too narrow), ``ABOVE`` too much (too wide)."""
        if self.share < self.low:
            return Side.BELOW
        if self.share > self.high:
            return Side.ABOVE
        return None

    @property
    def passed(self) -> bool:
        """Whether the coverage agrees with the mass."""
        return self.side is None


@dataclass(frozen=True, slots=True)
class BayesMetrics:
    """The least-squares models' figures, for the Bayesian forecasts, plus coverage.

    Every figure of :class:`~energy.domain.baseline_models.ModelMetrics` is
    computed the same way, on the same periods, from the posterior predictive
    mean. Coverage is the share of validation periods whose real energy fell
    inside the predictive interval: it should be close to the interval's mass.

    Attributes:
        point: the least-squares figures, for the posterior mean.
        coverage_94: the share inside the 94 % predictive interval.
        coverage_90: the share inside the 90 % predictive interval.
        mean_width_94: the mean width of the 94 % interval, in kWh.
        mean_width_90: the mean width of the 90 % interval, in kWh.
        ml_coverage_90: the share inside the least-squares model's 90 %
            alert band, over the same periods. The band is 1.645 standard
            deviations of these very errors, so it is not out of sample.
    """

    point: ModelMetrics
    coverage_94: float
    coverage_90: float
    mean_width_94: float
    mean_width_90: float
    ml_coverage_90: float

    @property
    def coverage_checks(self) -> tuple[CoverageCheck, CoverageCheck]:
        """The 94 % and the 90 % predictive intervals' coverage, checked against their mass."""
        periods = self.point.validation_periods
        return (
            CoverageCheck.of(CREDIBLE_MASS, self.coverage_94, periods),
            CoverageCheck.of(ML_BAND_MASS, self.coverage_90, periods),
        )


@dataclass(frozen=True, slots=True)
class BayesHistoryPoint:
    """One period of the history the Bayesian model was judged on.

    Attributes:
        period: the first day of the month, or the day.
        actual: the real energy.
        inputs: the variables' values in that period.
        predicted: the one-step posterior predictive mean, or ``None``
            before the validation window.
        low_94: the 94 % predictive interval's lower end, or ``None``.
        high_94: its upper end, or ``None``.
        low_90: the 90 % predictive interval's lower end, or ``None``.
        high_90: its upper end, or ``None``.
        ml_predicted: the least-squares one-step forecast, or ``None``.
        naive: the previous period's value, or ``None``.
    """

    period: date
    actual: float
    inputs: Mapping[str, float]
    predicted: float | None = None
    low_94: float | None = None
    high_94: float | None = None
    low_90: float | None = None
    high_90: float | None = None
    ml_predicted: float | None = None
    naive: float | None = None


@dataclass(frozen=True, slots=True)
class SensitivityItem:
    """One parameter under the diffuse and the tight priors.

    Attributes:
        name: the parameter.
        diffuse_mean: its posterior mean with the diffuse priors.
        tight_mean: its posterior mean with the tight priors.
        diffuse_sd: its posterior standard deviation with the diffuse priors.
        shift_in_sd: |tight - diffuse| / diffuse_sd.
        width_ratio: the tight 94 % interval's width over the diffuse one's.
    """

    name: str
    diffuse_mean: float
    tight_mean: float
    diffuse_sd: float
    shift_in_sd: float
    width_ratio: float


@dataclass(frozen=True, slots=True)
class Sensitivity:
    """The final fit again with tighter priors: do the priors move the answer?

    Attributes:
        priors: the tighter priors.
        items: one per coefficient and the intercept, then sigma.
        diagnostics: the tight fit's convergence.
    """

    priors: PriorSet
    items: tuple[SensitivityItem, ...]
    diagnostics: Diagnostics

    @property
    def max_shift_in_sd(self) -> float:
        """The largest shift of any parameter."""
        return max(item.shift_in_sd for item in self.items)

    @property
    def data_dominated(self) -> bool:
        """Whether no parameter moved by :data:`SENSITIVITY_SHIFT_LIMIT` sd or more."""
        return self.max_shift_in_sd < SENSITIVITY_SHIFT_LIMIT


@dataclass(frozen=True, slots=True)
class PosteriorDraws:
    """The posterior, thinned for the API, in kWh units.

    Draw ``i`` is one plausible line: ``intercept[i] + sum(coefficients[name][i]
    * (value - reference))``, with every variable measured from its reference
    as in :func:`~energy.domain.baseline_models.forecast`. ``noise[i]`` is a
    fixed standard-normal number drawn at training: ``sigma[i] * noise[i]``
    is that draw's error for a single period, so a predictive interval needs
    no random number when it is served, and the same values always give the
    same answer.

    Attributes:
        intercept: the intercept with every variable at its reference.
        coefficients: one sequence per variable, in the order of the equation.
        sigma: the noise's standard deviation.
        noise: the fixed standard-normal numbers.
    """

    intercept: tuple[float, ...]
    coefficients: Mapping[str, tuple[float, ...]]
    sigma: tuple[float, ...]
    noise: tuple[float, ...]

    def __post_init__(self) -> None:
        """Every sequence has one value per draw."""
        sizes = {len(self.intercept), len(self.sigma), len(self.noise)}
        sizes |= {len(values) for values in self.coefficients.values()}
        if len(sizes) != 1 or not self.intercept:
            msg = f"posterior draws of unequal or zero length: {sorted(sizes)}"
            raise ValueError(msg)

    @property
    def size(self) -> int:
        """How many draws there are."""
        return len(self.intercept)


@dataclass(frozen=True, slots=True)
class Timings:
    """How long training took, in seconds."""

    compile_seconds: float
    folds_seconds: float
    final_seconds: float
    sensitivity_seconds: float

    @property
    def total_seconds(self) -> float:
        """Everything together."""
        return (
            self.compile_seconds
            + self.folds_seconds
            + self.final_seconds
            + self.sensitivity_seconds
        )


@dataclass(frozen=True, slots=True)
class Scaling:
    """How the training window was standardised for the priors.

    Attributes:
        target_mean: the mean kWh of the window.
        target_sd: its standard deviation.
        feature_means: the mean of each numeric variable.
        feature_sds: the standard deviation of each numeric variable.
    """

    target_mean: float
    target_sd: float
    feature_means: Mapping[str, float]
    feature_sds: Mapping[str, float]


@dataclass(frozen=True, slots=True)
class BayesianModel:
    """A trained Bayesian model, as it is stored and served.

    Attributes:
        spec: what it predicts and from what: the least-squares model's spec.
        priors: the priors it was trained with.
        sampling: how its posterior was drawn.
        intercept: the intercept with every variable at its reference.
        coefficients: one per variable, in the order of ``spec.features``.
        sigma: the noise of a single period.
        metrics: its validation figures and coverage.
        ml_metrics: the least-squares model's figures, refitted on the same rows.
        diagnostics: the final fit's convergence.
        fold_diagnostics: the worst convergence over the validation folds.
        failed_folds: the validation periods whose fit did not converge.
        history: every period it was trained or judged on, oldest first.
        ranges: the values each variable took over the training window.
        training_start: the first period of the training window.
        training_end: the last period of the training window.
        n_training: the periods in the training window.
        coverage: the share of the window's calendar periods with data.
        scaling: how the window was standardised.
        loo: LOO and WAIC of the final fit.
        ppc: its posterior predictive check.
        residuals: its residuals and their autocorrelation.
        sensitivity: the tight-prior fit, or ``None`` when it was not run.
        draws: the thinned posterior the API forecasts with.
        timings: how long training took.
        trained_at: when it was stored; ``None`` before.
        audit_file: the NetCDF file holding the full posterior; ``None`` before.
        audit_sha256: that file's SHA-256; ``None`` before.
    """

    spec: ModelSpec
    priors: PriorSet
    sampling: SamplingSettings
    intercept: ParameterPosterior
    coefficients: tuple[ParameterPosterior, ...]
    sigma: ParameterPosterior
    metrics: BayesMetrics
    ml_metrics: ModelMetrics
    diagnostics: Diagnostics
    fold_diagnostics: Diagnostics
    failed_folds: tuple[date, ...]
    history: tuple[BayesHistoryPoint, ...]
    ranges: tuple[FeatureRange, ...]
    training_start: date
    training_end: date
    n_training: int
    coverage: float
    scaling: Scaling
    loo: LooResult
    ppc: PosteriorPredictiveCheck
    residuals: ResidualCheck
    sensitivity: Sensitivity | None
    draws: PosteriorDraws
    timings: Timings
    trained_at: datetime | None = None
    audit_file: str | None = None
    audit_sha256: str | None = field(default=None)

    @property
    def converged(self) -> bool:
        """Whether the final fit, every fold and the sensitivity fit converged."""
        sensitivity_ok = self.sensitivity is None or self.sensitivity.diagnostics.passed
        return self.diagnostics.passed and self.fold_diagnostics.passed and sensitivity_ok

    def coefficient(self, feature: str) -> ParameterPosterior:
        """Return the posterior of one variable's coefficient.

        Raises:
            KeyError: if the model has no such variable.
        """
        for coefficient in self.coefficients:
            if coefficient.name == feature:
                return coefficient
        raise KeyError(feature)

    def range_of(self, feature: str) -> FeatureRange | None:
        """Return the training range of one variable, if it was recorded."""
        return next((item for item in self.ranges if item.feature == feature), None)

    @property
    def next_period(self) -> date:
        """The period after the last one of the history."""
        last = self.history[-1].period if self.history else self.training_end
        return next_period(last, self.spec.granularity)


@dataclass(frozen=True, slots=True)
class BayesForecast:
    """The forecast of one period, from every posterior draw.

    Attributes:
        model_key: the model.
        period: the period forecast: the one after the history.
        prediction: the posterior predictive mean.
        median: the posterior predictive median.
        credible_low: the 94 % credible interval of the line's value: the
            uncertainty about the coefficients alone.
        credible_high: its upper end.
        low: the 94 % predictive interval's lower end, never below zero:
            where the period's real energy should fall.
        high: its upper end.
        low_90: the 90 % predictive interval's lower end, never below zero.
        high_90: its upper end.
        intercept: the intercept's mean over the served draws, at the references.
        terms: one per variable, with the coefficients' means over the served
            draws; the intercept plus the contributions is ``prediction``. The
            summary's means (:attr:`ParameterPosterior.mean`) are over every
            draw, so they may differ from these by sampling noise.
        per_unit: the prediction per equivalent battery, when ``eq`` > 0.
        outside_training: the variables whose value lies outside the range
            the model was trained on.
    """

    model_key: ModelKey
    period: date
    prediction: float
    median: float
    credible_low: float
    credible_high: float
    low: float
    high: float
    low_90: float
    high_90: float
    intercept: float
    terms: tuple[Term, ...]
    per_unit: float | None
    outside_training: tuple[str, ...] = field(default=())


def quantile(ordered: Sequence[float], q: float) -> float:
    """The ``q`` quantile of values sorted ascending, by linear interpolation.

    The same rule as NumPy's default, so the trainer's and the API's
    intervals of the same draws agree.
    """
    if not ordered:
        msg = "quantile of no values"
        raise ValueError(msg)
    position = q * (len(ordered) - 1)
    below = math.floor(position)
    above = min(below + 1, len(ordered) - 1)
    return ordered[below] + (ordered[above] - ordered[below]) * (position - below)


def equal_tailed(ordered: Sequence[float], mass: float) -> tuple[float, float]:
    """The interval leaving (1 - mass) / 2 of sorted values on each side."""
    tail = (1.0 - mass) / 2.0
    return quantile(ordered, tail), quantile(ordered, 1.0 - tail)


def forecast_from_draws(model: BayesianModel, inputs: Mapping[str, float]) -> BayesForecast:
    """Forecast the period after the history from every stored posterior draw.

    Each draw gives one line's value for the inputs (``mu``) and, with its
    fixed noise, one plausible energy for the period (``mu + sigma * noise``).
    The mean of ``mu`` is the forecast; the spread of ``mu`` is the credible
    interval, and the spread of the noisy values the predictive one. The
    values are checked exactly as the least-squares forecast checks them.

    Args:
        model: the trained Bayesian model.
        inputs: one value per variable a person enters (``eq``, ``dias``,
            ``domingo``); a derived one (``sin_eq``) is worked out here.

    Returns:
        The forecast with its intervals, and every term of the equation with
        the coefficients' posterior means.

    Raises:
        InvalidForecastInputError: if a value is unknown, missing or out of range.
    """
    spec = model.spec
    values = checked_inputs(spec, inputs)
    draws = model.draws
    offsets = [values[feature.name] - (feature.reference or 0.0) for feature in spec.features]
    columns = [draws.coefficients[feature.name] for feature in spec.features]
    mu = [
        draws.intercept[i]
        + sum(column[i] * offset for column, offset in zip(columns, offsets, strict=True))
        for i in range(draws.size)
    ]
    noisy = sorted(m + s * e for m, s, e in zip(mu, draws.sigma, draws.noise, strict=True))
    if not all(
        math.isfinite(value) for value in noisy
    ):  # pragma: no cover - stored draws are finite
        raise InvalidForecastInputError("The forecast is not a number", model_key=spec.key.value)

    # The means of the served draws, not the summary's means over every draw:
    # only so do the intercept and the contributions add up to the prediction.
    terms = []
    for feature, column, offset in zip(spec.features, columns, offsets, strict=True):
        mean = statistics.fmean(column)
        terms.append(
            Term(feature.name, mean, values[feature.name], feature.reference, mean * offset)
        )
    intercept = statistics.fmean(draws.intercept)
    prediction = statistics.fmean(mu)
    credible_low, credible_high = equal_tailed(sorted(mu), CREDIBLE_MASS)
    low, high = equal_tailed(noisy, CREDIBLE_MASS)
    low_90, high_90 = equal_tailed(noisy, ML_BAND_MASS)
    outside = tuple(
        name
        for name, value in values.items()
        if (span := model.range_of(name)) is not None and not span.minimum <= value <= span.maximum
    )
    production = values.get("eq", 0.0)
    return BayesForecast(
        model_key=spec.key,
        period=model.next_period,
        prediction=prediction,
        median=quantile(noisy, 0.5),
        credible_low=credible_low,
        credible_high=credible_high,
        low=max(0.0, low),
        high=high,
        low_90=max(0.0, low_90),
        high_90=high_90,
        intercept=intercept,
        terms=tuple(terms),
        per_unit=prediction / production if production > 0 else None,
        outside_training=outside,
    )


def bayesian_equation(model: BayesianModel) -> str:
    """The equation with the posterior means, every variable measured from its reference."""
    parts = [f"{model.spec.target} = {model.intercept.mean:,.0f}"]
    for feature, coefficient in zip(model.spec.features, model.coefficients, strict=True):
        sign = "-" if coefficient.mean < 0 else "+"
        variable = (
            feature.name
            if feature.reference is None
            else f"({feature.name} - {feature.reference:g})"
        )
        digits = 2 if abs(coefficient.mean) < 100 else 0  # noqa: PLR2004 - readable rounding
        parts.append(f"{sign} {abs(coefficient.mean):,.{digits}f} * {variable}")
    return " ".join(parts) + " + Normal(0, sigma)"


def _diagnostics_line(label: str, diagnostics: Diagnostics) -> str:
    verdict = "ok" if diagnostics.passed else "FAILED: " + "; ".join(diagnostics.failures())
    return (
        f"  {label}: max R-hat {diagnostics.max_r_hat:.4f}, min ESS bulk "
        f"{diagnostics.min_ess_bulk:,.0f} / tail {diagnostics.min_ess_tail:,.0f}, "
        f"divergences {diagnostics.divergences} ({verdict})"
    )


def describe_bayesian_model(model: BayesianModel) -> list[str]:
    """Lines that describe a trained Bayesian model, for the command line."""
    metrics = model.metrics.point
    ml = model.ml_metrics
    unit = "days" if model.spec.granularity is Granularity.DAY else "months"
    stored = model.trained_at.isoformat(timespec="seconds") if model.trained_at else "not stored"
    lines = [
        f"{model.spec.key.value}: {bayesian_equation(model)}",
        f"  priors ({model.priors.name}): {model.priors.describe()}",
        f"  sampler {model.sampling.sampler.value}, {model.sampling.chains} chains x "
        f"{model.sampling.draws} draws (+{model.sampling.tune} tuning), seed {model.sampling.seed}",
        f"  trained on {model.training_start} to {model.training_end} "
        f"({model.n_training} {unit}, coverage {model.coverage:.0%}); stored {stored}",
        _diagnostics_line("final fit", model.diagnostics),
        _diagnostics_line(f"worst of {metrics.validation_periods} folds", model.fold_diagnostics),
    ]
    for parameter in (model.intercept, *model.coefficients, model.sigma):
        ols = "" if parameter.ols is None else f", OLS {parameter.ols:,.4g}"
        lines.append(
            f"  {parameter.name}: mean {parameter.mean:,.4g} (sd {parameter.sd:,.3g}), "
            f"94 % HDI [{parameter.hdi_low:,.4g}, {parameter.hdi_high:,.4g}], "
            f"P(>0) {parameter.prob_positive:.3f}{ols}"
        )
    lines += [
        f"  validation, Bayes: R2 {metrics.validation_r2:.3f}, "
        f"WAPE {metrics.validation_wape:.2f} %, MASE {metrics.validation_mase:.3f}, "
        f"MAE {metrics.validation_mae:,.0f}, DM p {metrics.diebold_mariano_p:.3f}",
        f"  validation, OLS:   R2 {ml.validation_r2:.3f}, WAPE {ml.validation_wape:.2f} %, "
        f"MASE {ml.validation_mase:.3f}, MAE {ml.validation_mae:,.0f}, "
        f"DM p {ml.diebold_mariano_p:.3f}; naive WAPE {ml.naive_wape:.2f} %",
        f"  coverage: 94 % interval {model.metrics.coverage_94:.1%}, "
        f"90 % interval {model.metrics.coverage_90:.1%}, OLS 90 % band "
        f"{model.metrics.ml_coverage_90:.1%}",
        f"  residual ACF lags 1-{len(model.residuals.acf[:7])}: "
        + ", ".join(f"{value:+.2f}" for value in model.residuals.acf[:7])
        + f" (band +/-{model.residuals.band:.2f}); Ljung-Box({model.residuals.ljung_box_lags}) "
        f"p {model.residuals.ljung_box_p:.3g}",
        f"  LOO elpd {model.loo.elpd_loo:,.1f} (se {model.loo.se_loo:,.1f}, p_loo "
        f"{model.loo.p_loo:.2f}, Pareto k > {model.loo.pareto_k_threshold:.2f}: "
        f"{model.loo.pareto_k_bad + model.loo.pareto_k_very_bad}); "
        f"WAIC elpd {model.loo.elpd_waic:,.1f}",
    ]
    if model.sensitivity is not None:
        verdict = "data-dominated" if model.sensitivity.data_dominated else "PRIOR-SENSITIVE"
        lines.append(
            f"  sensitivity ({model.sensitivity.priors.name}): max shift "
            f"{model.sensitivity.max_shift_in_sd:.3f} sd ({verdict})"
        )
        lines.append(_diagnostics_line("tight fit", model.sensitivity.diagnostics))
    timings = model.timings
    lines.append(
        f"  time: compile {timings.compile_seconds:.1f} s, folds {timings.folds_seconds:.1f} s, "
        f"final {timings.final_seconds:.1f} s, sensitivity {timings.sensitivity_seconds:.1f} s "
        f"(total {timings.total_seconds:.1f} s)"
    )
    return lines


__all__ = [
    "COVERAGE_Z",
    "CREDIBLE_MASS",
    "DIFFUSE",
    "INTERCEPT",
    "LJUNG_BOX_ALPHA",
    "MAX_DIVERGENCES",
    "MAX_R_HAT",
    "MIN_ESS",
    "ML_BAND_MASS",
    "PPC_P_HIGH",
    "PPC_P_LOW",
    "PRIOR_SETS",
    "SENSITIVITY_SHIFT_LIMIT",
    "SERVED_DRAWS",
    "SIGMA",
    "TIGHT",
    "BayesForecast",
    "BayesHistoryPoint",
    "BayesMetrics",
    "BayesianModel",
    "CoverageCheck",
    "Density",
    "Diagnostics",
    "LooResult",
    "ParameterPosterior",
    "PosteriorDraws",
    "PosteriorPredictiveCheck",
    "PpcDensity",
    "PpcStatistic",
    "PriorSet",
    "ResidualCheck",
    "SamplerName",
    "SamplingSettings",
    "Scaling",
    "Sensitivity",
    "SensitivityItem",
    "Side",
    "SigmaFamily",
    "Timings",
    "bayesian_equation",
    "describe_bayesian_model",
    "equal_tailed",
    "forecast_from_draws",
    "quantile",
]
