// The Bayesian counterparts of the energy baseline models
// (src/energy/api/routers/bayesian_models.py, ADR 0013): the ones in force,
// one in full, and its forecast for the values a person enters. The API
// summarises the posterior and does the forecast's arithmetic over its
// stored draws; the app draws what it is given.
import type { Api } from "./client";
import type { Granularity, ModelMetrics } from "./models";

/** Which way a check failed. */
export type Side = "below" | "above";

/** One Bayesian model in force. */
export interface BayesModelSummary {
  key: string;
  area: string;
  granularity: Granularity;
  target: string;
  unit: string;
  trained_at: string;
  training_start: string;
  training_end: string;
  n_training: number;
  coverage: number;
  validation_wape: number;
  validation_mase: number;
  converged: boolean;
  priors: string;
  sampler: "nutpie" | "pymc";
}

/** A density on a grid: the posterior's, or its prior's on the same grid. */
export interface Density {
  x: number[];
  y: number[];
}

/** What the model believes about one parameter after seeing the data. */
export interface BayesParameter {
  name: string;
  mean: number;
  median: number;
  sd: number;
  /** The highest-density interval holding `credible_mass` of the posterior. */
  hdi_low: number;
  hdi_high: number;
  /** The posterior probability that the parameter is above zero. */
  prob_positive: number;
  excludes_zero: boolean;
  /** The least-squares estimate of the same parameter. */
  ols: number | null;
  density: Density;
  prior_density: Density | null;
  prior_sd: number | null;
}

export interface BayesFeature {
  name: string;
  kind: "numeric" | "binary";
  entered: boolean;
  minimum: number | null;
  maximum: number | null;
  reference: number | null;
  training_minimum: number | null;
  training_maximum: number | null;
  default: number | null;
  coefficient: BayesParameter;
}

export interface PriorSet {
  name: string;
  intercept_sd: number;
  coefficient_sd: number;
  sigma_scale: number;
  sigma_family: "half_normal" | "half_cauchy";
  description: string;
}

export interface Diagnostics {
  max_r_hat: number;
  min_ess_bulk: number;
  min_ess_tail: number;
  divergences: number;
  /** Each check against its threshold, judged by the API. */
  r_hat_passed: boolean;
  ess_bulk_passed: boolean;
  ess_tail_passed: boolean;
  divergences_passed: boolean;
  passed: boolean;
  failures: string[];
}

export interface Convergence {
  final: Diagnostics;
  worst_fold: Diagnostics;
  failed_folds: string[];
  thresholds: { max_r_hat: number; min_ess: number; max_divergences: number };
}

export interface BayesMetrics {
  point: ModelMetrics;
  coverage_94: number;
  coverage_90: number;
  mean_width_94: number;
  mean_width_90: number;
  ml_coverage_90: number;
  /** The 94 % and 90 % intervals' coverage, checked against their mass. */
  coverage_checks: CoverageCheck[];
}

/** Whether an interval's coverage agrees with its mass over the validation periods. */
export interface CoverageCheck {
  mass: number;
  share: number;
  periods: number;
  /** The range of shares that agree with the mass. */
  low: number;
  high: number;
  passed: boolean;
  /** When it does not: "below" (too narrow an interval) or "above" (too wide). */
  side: Side | null;
}

export interface BayesComparison {
  bayesian: ModelMetrics;
  least_squares: ModelMetrics;
  bayesian_coverage_94: number;
  bayesian_coverage_90: number;
  least_squares_coverage_90: number;
  coefficients: {
    name: string;
    bayesian_mean: number;
    hdi_low: number;
    hdi_high: number;
    least_squares: number | null;
  }[];
}

export interface PpcStatistic {
  name: string;
  observed: number;
  replicated_mean: number;
  replicated_low: number;
  replicated_high: number;
  /** The share of replicated data sets whose statistic is at least the observed one. */
  p_value: number;
  /** Whether p lies within the check's range. */
  passed: boolean;
  /** When it does not: where the real value sits against the simulated ones. */
  side: Side | null;
}

export interface Ppc {
  statistics: PpcStatistic[];
  density: {
    x: number[];
    observed: number[];
    replicated_mean: number[];
    replicated_low: number[];
    replicated_high: number[];
  };
  p_low: number;
  p_high: number;
}

export interface Loo {
  elpd_loo: number;
  se_loo: number;
  p_loo: number;
  pareto_k_threshold: number;
  pareto_k_good: number;
  pareto_k_bad: number;
  pareto_k_very_bad: number;
  max_pareto_k: number;
  elpd_waic: number;
  se_waic: number;
  p_waic: number;
}

export interface Residuals {
  periods: string[];
  residuals: number[];
  acf_lags: number[];
  acf: number[];
  /** 1.96 / √n: autocorrelations inside ±band are what independent errors give. */
  band: number;
  ljung_box_lags: number;
  ljung_box_stat: number;
  ljung_box_p: number;
  ljung_box_alpha: number;
  /** Whether Ljung-Box finds no autocorrelation, judged by the API. */
  independent: boolean;
}

export interface Sensitivity {
  priors: PriorSet;
  items: {
    name: string;
    diffuse_mean: number;
    tight_mean: number;
    diffuse_sd: number;
    shift_in_sd: number;
    width_ratio: number;
  }[];
  diagnostics: Diagnostics;
  max_shift_in_sd: number;
  shift_limit: number;
  data_dominated: boolean;
}

export interface BayesHistoryPoint {
  period: string;
  actual: number;
  inputs: Record<string, number>;
  /** The validation's posterior mean one step ahead; null before the validation window. */
  predicted: number | null;
  low_94: number | null;
  high_94: number | null;
  low_90: number | null;
  high_90: number | null;
  ml_predicted: number | null;
  naive: number | null;
}

export interface BayesModelDetail extends BayesModelSummary {
  sources: string[];
  equation: string;
  credible_mass: number;
  ml_band_mass: number;
  prior_set: PriorSet;
  sampling: {
    sampler: "nutpie" | "pymc";
    chains: number;
    tune: number;
    draws: number;
    seed: number;
  };
  intercept: BayesParameter;
  features: BayesFeature[];
  sigma: BayesParameter;
  convergence: Convergence;
  metrics: BayesMetrics;
  comparison: BayesComparison;
  ppc: Ppc;
  loo: Loo;
  residuals: Residuals;
  sensitivity: Sensitivity | null;
  served_draws: number;
  next_period: string;
  history: BayesHistoryPoint[];
}

export interface BayesForecast {
  key: string;
  unit: string;
  period: string;
  /** The mean of the predictive draws. */
  prediction: number;
  median: number;
  /** Where the expected consumption lies: the uncertainty of the line only. */
  credible_low: number;
  credible_high: number;
  /** Where one period's consumption lies: the line's uncertainty and the period's own noise. */
  low: number;
  high: number;
  low_90: number;
  high_90: number;
  interval_mass: number;
  draws: number;
  intercept: number;
  terms: {
    feature: string;
    coefficient: number;
    value: number;
    reference: number | null;
    contribution: number;
  }[];
  per_unit: number | null;
  outside_training: string[];
}

export function fetchBayesModels(api: Api, signal?: AbortSignal): Promise<BayesModelSummary[]> {
  return api.get<BayesModelSummary[]>("/bayesian-models", signal);
}

export function fetchBayesModel(
  api: Api,
  key: string,
  signal?: AbortSignal,
): Promise<BayesModelDetail> {
  return api.get<BayesModelDetail>(`/bayesian-models/${encodeURIComponent(key)}`, signal);
}

export async function forecastBayesModel(
  api: Api,
  key: string,
  inputs: Record<string, number>,
  signal?: AbortSignal,
): Promise<BayesForecast> {
  const sent = await api.postJson<BayesForecast>(
    `/bayesian-models/${encodeURIComponent(key)}/forecast`,
    { inputs },
    signal,
  );
  return sent.body;
}
