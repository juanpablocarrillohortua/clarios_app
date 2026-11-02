// "Modelos" → "Bayesianos": the tabs, and every panel of a Bayesian model.
// The stand-in API answers as the real one does, with a hand-made OREC model
// whose figures are round; its forecast is a fixed line with fixed
// intervals, so the test can tell which values were sent and what is shown.
// The app computes nothing of its own: every figure checked here is the
// stand-in's, written the Spanish way.
import { configure, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type {
  BayesForecast,
  BayesModelDetail,
  BayesModelSummary,
  BayesParameter,
} from "../api/bayesianModels";
import type { ModelMetrics } from "../api/models";
import es from "../i18n/es.json";
import { paths } from "../paths";
import { json, renderAppAt, stubApi, viewer } from "../test/render";

const texts = es.models.bayes;

afterEach(() => {
  vi.unstubAllGlobals();
});

configure({ asyncUtilTimeout: 5000 });

const summary: BayesModelSummary = {
  key: "orec_mensual",
  area: "OREC",
  granularity: "month",
  target: "kwh",
  unit: "kWh",
  trained_at: "2026-10-29T12:00:00Z",
  training_start: "2026-04-01",
  training_end: "2026-06-01",
  n_training: 3,
  coverage: 1,
  validation_wape: 4.9,
  validation_mase: 0.5,
  converged: true,
  priors: "diffuse",
  sampler: "nutpie",
};

/** A parameter whose density is a triangle on five points, and whose prior is almost flat. */
function parameter(
  name: string,
  mean: number,
  sd: number,
  overrides: Partial<BayesParameter> = {},
): BayesParameter {
  const x = [-2, -1, 0, 1, 2].map((step) => mean + step * sd);
  return {
    name,
    mean,
    median: mean,
    sd,
    hdi_low: mean - 1.88 * sd,
    hdi_high: mean + 1.88 * sd,
    prob_positive: 1,
    excludes_zero: true,
    ols: mean,
    density: { x, y: [0.05, 0.25, 0.4, 0.25, 0.05] },
    prior_density: { x, y: [0.001, 0.001, 0.001, 0.001, 0.001] },
    prior_sd: 10,
    ...overrides,
  };
}

const leastSquares: ModelMetrics = {
  train_r2: 0.75,
  train_wape: 3.8,
  validation_r2: 0.91,
  validation_mae: 27085,
  validation_wape: 4.89,
  validation_mase: 0.48,
  naive_wape: 10.21,
  diebold_mariano_p: 0.027,
  alert_band: 50000,
  validation_periods: 24,
};
const bayesian: ModelMetrics = { ...leastSquares, validation_wape: 4.91, validation_mae: 27150 };
const diagnostics = {
  max_r_hat: 1.001,
  min_ess_bulk: 4080,
  min_ess_tail: 2950,
  divergences: 0,
  r_hat_passed: true,
  ess_bulk_passed: true,
  ess_tail_passed: true,
  divergences_passed: true,
  passed: true,
  failures: [],
};

const intercept = parameter("intercepto", 100000, 20000);
const eq = parameter("eq", 5, 0.25);
// Its interval holds zero: the data cannot tell its sign.
const dias = parameter("dias", 6000, 6000, { prob_positive: 0.84, excludes_zero: false });
const sigma = parameter("sigma", 30000, 4000);

const orec: BayesModelDetail = {
  ...summary,
  sources: ["data/Base_de_datos.xlsx, hoja OREC"],
  equation: "kwh = 100,000 + 5.00 * eq + 6,000 * (dias - 30) + Normal(0, sigma)",
  credible_mass: 0.94,
  ml_band_mass: 0.9,
  prior_set: {
    name: "diffuse",
    intercept_sd: 10,
    coefficient_sd: 10,
    sigma_scale: 10,
    sigma_family: "half_normal",
    description: "intercept ~ Normal(0, 10), coefficient ~ Normal(0, 10), sigma ~ HalfNormal(10)",
  },
  sampling: { sampler: "nutpie", chains: 4, tune: 1000, draws: 1000, seed: 20261029 },
  intercept,
  features: [
    {
      name: "eq",
      kind: "numeric",
      entered: true,
      minimum: 0,
      maximum: null,
      reference: null,
      training_minimum: 40000,
      training_maximum: 90000,
      default: 70000,
      coefficient: eq,
    },
    {
      name: "dias",
      kind: "numeric",
      entered: true,
      minimum: 28,
      maximum: 31,
      reference: 30,
      training_minimum: 28,
      training_maximum: 31,
      default: 31,
      coefficient: dias,
    },
  ],
  sigma,
  convergence: {
    final: diagnostics,
    worst_fold: { ...diagnostics, max_r_hat: 1.004 },
    failed_folds: [],
    thresholds: { max_r_hat: 1.01, min_ess: 400, max_divergences: 0 },
  },
  metrics: {
    point: bayesian,
    coverage_94: 0.875,
    coverage_90: 0.7917,
    mean_width_94: 82000,
    mean_width_90: 62000,
    ml_coverage_90: 0.8333,
    coverage_checks: [
      { mass: 0.94, share: 0.875, periods: 24, low: 0.845, high: 1, passed: true, side: null },
      { mass: 0.9, share: 0.7917, periods: 24, low: 0.78, high: 1, passed: true, side: null },
    ],
  },
  comparison: {
    bayesian,
    least_squares: leastSquares,
    bayesian_coverage_94: 0.875,
    bayesian_coverage_90: 0.7917,
    least_squares_coverage_90: 0.8333,
    coefficients: [intercept, eq, dias, sigma].map((item) => ({
      name: item.name,
      bayesian_mean: item.mean,
      hdi_low: item.hdi_low,
      hdi_high: item.hdi_high,
      least_squares: item.ols,
    })),
  },
  ppc: {
    statistics: [
      {
        name: "mean",
        observed: 450000,
        replicated_mean: 450100,
        replicated_low: 440000,
        replicated_high: 460000,
        p_value: 0.49,
        passed: true,
        side: null,
      },
      {
        name: "min",
        observed: 400000,
        replicated_mean: 360000,
        replicated_low: 330000,
        replicated_high: 390000,
        // The real minimum sits above every simulated one: the API says so.
        p_value: 0.01,
        passed: false,
        side: "above",
      },
    ],
    density: {
      x: [400000, 450000, 500000],
      observed: [0.3, 0.4, 0.3],
      replicated_mean: [0.3, 0.4, 0.3],
      replicated_low: [0.1, 0.2, 0.1],
      replicated_high: [0.5, 0.6, 0.5],
    },
    p_low: 0.025,
    p_high: 0.975,
  },
  loo: {
    elpd_loo: -7.6,
    se_loo: 4.5,
    p_loo: 3.95,
    pareto_k_threshold: 0.7,
    pareto_k_good: 3,
    pareto_k_bad: 0,
    pareto_k_very_bad: 0,
    max_pareto_k: 0.2,
    elpd_waic: -7.5,
    se_waic: 4.4,
    p_waic: 3.9,
  },
  residuals: {
    periods: ["2026-04-01", "2026-05-01", "2026-06-01"],
    residuals: [-500, 1000, -500],
    acf_lags: [1, 2],
    acf: [0.07, -0.12],
    band: 0.33,
    ljung_box_lags: 1,
    ljung_box_stat: 0.03,
    ljung_box_p: 0.192,
    ljung_box_alpha: 0.05,
    independent: true,
  },
  sensitivity: {
    priors: {
      name: "tight",
      intercept_sd: 1,
      coefficient_sd: 1,
      sigma_scale: 1,
      sigma_family: "half_normal",
      description: "tight",
    },
    items: [],
    diagnostics,
    max_shift_in_sd: 0.056,
    shift_limit: 0.1,
    data_dominated: true,
  },
  served_draws: 1000,
  next_period: "2026-07-01",
  history: [
    {
      period: "2026-05-01",
      actual: 450000,
      inputs: { eq: 70000, dias: 31 },
      predicted: 451000,
      low_94: 410000,
      high_94: 492000,
      low_90: 420000,
      high_90: 482000,
      ml_predicted: 451200,
      naive: 400000,
    },
  ],
};

/** The stand-in's forecast: the posterior means' line, with intervals at fixed distances. */
function forecastOf(inputs: Record<string, number>): BayesForecast {
  const eqValue = inputs.eq ?? 0;
  const days = inputs.dias ?? 30;
  const prediction = 100000 + 5 * eqValue + 6000 * (days - 30);
  return {
    key: "orec_mensual",
    unit: "kWh",
    period: "2026-07-01",
    prediction,
    median: prediction,
    credible_low: prediction - 10000,
    credible_high: prediction + 10000,
    low: prediction - 60000,
    high: prediction + 60000,
    low_90: prediction - 50000,
    high_90: prediction + 50000,
    interval_mass: 0.94,
    draws: 1000,
    intercept: 100000,
    terms: [
      { feature: "eq", coefficient: 5, value: eqValue, reference: null, contribution: 5 * eqValue },
      {
        feature: "dias",
        coefficient: 6000,
        value: days,
        reference: 30,
        contribution: 6000 * (days - 30),
      },
    ],
    per_unit: eqValue > 0 ? prediction / eqValue : null,
    outside_training: [],
  };
}

function stubBayes(
  detail: () => Response = () => json(orec),
  listed: BayesModelSummary[] = [summary],
) {
  return stubApi({
    me: viewer,
    answers: {
      "/api/models": () => json([]),
      "/api/bayesian-models": () => json(listed),
      "/api/bayesian-models/orec_mensual": detail,
      "/api/bayesian-models/orec_mensual/forecast": (init?: RequestInit) => {
        const body = JSON.parse(String(init?.body)) as { inputs: Record<string, number> };
        return json(forecastOf(body.inputs));
      },
    },
  });
}

/** The inputs of every forecast the page asked for, in order. */
function sentInputs(fetchStub: ReturnType<typeof stubApi>): Record<string, number>[] {
  return fetchStub.mock.calls
    .filter(([input]) => String(input) === "/api/bayesian-models/orec_mensual/forecast")
    .map(
      ([, init]) =>
        (JSON.parse(String((init as RequestInit).body)) as { inputs: Record<string, number> })
          .inputs,
    );
}

describe("the models' tabs", () => {
  it("shows both tabs, the least-squares one first, and keeps the model when switching", async () => {
    const user = userEvent.setup();
    stubBayes();
    renderAppAt(`${paths.models}?modelo=orec_mensual`);

    const tabs = await screen.findByRole("navigation", { name: es.models.tabs.label });
    const ml = within(tabs).getByRole("link", { name: es.models.tabs.ml });
    expect(ml).toHaveAttribute("aria-current", "page");

    await user.click(within(tabs).getByRole("link", { name: es.models.tabs.bayesian }));

    expect(await screen.findByText(texts.intro)).toBeInTheDocument();
    const bayesianTab = within(
      screen.getByRole("navigation", { name: es.models.tabs.label }),
    ).getByRole("link", { name: es.models.tabs.bayesian });
    expect(bayesianTab).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: es.models.tabs.ml }).getAttribute("href")).toBe(
      `${paths.models}?modelo=orec_mensual`,
    );
  });
});

describe("a Bayesian model", () => {
  it("explains itself in plain words and writes its formula", async () => {
    stubBayes();
    renderAppAt(paths.bayesianModels);

    expect(await screen.findByText(texts.explain.heading)).toBeInTheDocument();
    expect(screen.getByText(es.models.predicts.orec_mensual)).toBeInTheDocument();
    expect(screen.getByText(texts.explain.prior)).toBeInTheDocument();
    expect(
      screen.getByText(texts.explain.posterior.replace("{{draws}}", "1.000")),
    ).toBeInTheDocument();
    expect(screen.getByText(/consumo esperado del escenario/)).toBeInTheDocument();
    expect(screen.getByTestId("bayes-formula")).toHaveTextContent("Normal(μt, σ)");
    expect(screen.getByTestId("bayes-formula")).toHaveTextContent("σ ~ media normal(10)");
    expect(screen.getByTestId("bayes-posterior-line")).toHaveTextContent(
      "μ = 100.000 + 5,00 × EQ + 6.000 × (Días del mes − 30) · σ = 30.000",
    );
  });

  it("draws every coefficient's density and flags the one whose interval holds zero", async () => {
    stubBayes();
    renderAppAt(paths.bayesianModels);

    const days = await screen.findByTestId("density-dias");
    const units = screen.getByTestId("density-eq");
    expect(within(days).getByTestId("holds-zero")).toHaveTextContent(texts.density.includesZero);
    expect(within(units).queryByTestId("holds-zero")).toBeNull();
    // P(β > 0) for the variables, and the least-squares mark on each chart.
    expect(within(days).getByText("0,840")).toBeInTheDocument();
    expect(within(units).getByTestId("ols-mark")).toBeInTheDocument();
    expect(screen.getByTestId("density-intercepto")).toBeInTheDocument();
    expect(screen.getByTestId("density-sigma")).toBeInTheDocument();
    // The prior is a thousandth of the posterior's peak: it reads as flat, and the page says so.
    expect(screen.getByText(texts.density.priorFlat)).toBeInTheDocument();
  });

  it("forecasts the defaults with both intervals, and sends a changed value", async () => {
    const user = userEvent.setup();
    const fetchStub = stubBayes();
    renderAppAt(paths.bayesianModels);

    // 100.000 + 5 × 70.000 + 6.000 × 1.
    expect(await screen.findByText("456.000")).toBeInTheDocument();
    expect(sentInputs(fetchStub)[0]).toEqual({ eq: 70000, dias: 31 });
    expect(
      screen.getByText("Intervalo predictivo del 94 %: 396.000 a 516.000 kWh", { exact: false }),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Consumo esperado (creíble del 94 %): 446.000 a 466.000 kWh"),
    ).toBeInTheDocument();

    const box = screen.getByRole("textbox", { name: es.models.features.eq.label });
    await user.clear(box);
    await user.type(box, "80000");
    await waitFor(() => expect(sentInputs(fetchStub).at(-1)).toEqual({ eq: 80000, dias: 31 }));
    expect(await screen.findByText("506.000")).toBeInTheDocument();
  });

  it("names its 94 % band in the chart's legend", async () => {
    stubBayes();
    renderAppAt(paths.bayesianModels);

    expect(await screen.findByText(texts.chart.band)).toBeInTheDocument();
    expect(screen.getByText(texts.chart.validation)).toBeInTheDocument();
    expect(screen.queryByText(es.models.chart.band)).toBeNull();
  });

  it("says the sampler converged, with each check and the sensitivity to the prior", async () => {
    stubBayes();
    renderAppAt(paths.bayesianModels);

    expect(await screen.findByTestId("diagnostics-badge")).toHaveTextContent(
      texts.diagnostics.passed,
    );
    const row = screen.getByText(texts.diagnostics.rHat).closest("tr") as HTMLElement;
    const [, , final, fold] = within(row).getAllByRole("cell");
    expect(final).toHaveTextContent("1,001");
    expect(fold).toHaveTextContent("1,004");
    expect(within(row).getAllByRole("img", { name: texts.check.passed })).toHaveLength(2);
    expect(screen.getByTestId("sensitivity")).toHaveTextContent("0,06 desviaciones típicas");
  });

  it("marks each failed check and says what it means", async () => {
    const worst = {
      ...diagnostics,
      max_r_hat: 1.05,
      divergences: 3,
      r_hat_passed: false,
      divergences_passed: false,
      passed: false,
    };
    stubBayes(() =>
      json({ ...orec, converged: false, convergence: { ...orec.convergence, worst_fold: worst } }),
    );
    renderAppAt(paths.bayesianModels);

    const row = (await screen.findByText(texts.diagnostics.rHat)).closest("tr") as HTMLElement;
    const [, , final, fold] = within(row).getAllByRole("cell");
    expect(within(final as HTMLElement).getByRole("img")).toHaveAccessibleName(texts.check.passed);
    expect(within(fold as HTMLElement).getByRole("img")).toHaveAccessibleName(texts.check.failed);
    const fit = texts.diagnostics.fit.fold;
    expect(
      screen.getByText(texts.diagnostics.fail.rHat.replace("{{fit}}", fit)),
    ).toBeInTheDocument();
    expect(
      screen.getByText(texts.diagnostics.fail.divergences.replace("{{fit}}", fit)),
    ).toBeInTheDocument();
    expect(screen.queryByText(texts.diagnostics.fail.essBulk.replace("{{fit}}", fit))).toBeNull();
  });

  it("says when the sampler did not converge, from the API's verdict", async () => {
    stubBayes(() => json({ ...orec, converged: false }));
    renderAppAt(paths.bayesianModels);

    expect(await screen.findByTestId("diagnostics-badge")).toHaveTextContent(
      texts.diagnostics.failed,
    );
  });

  it("lists the predictive check's statistics with their p", async () => {
    stubBayes();
    renderAppAt(paths.bayesianModels);

    const row = (await screen.findByText(texts.ppc.names.min)).closest("tr") as HTMLElement;
    expect(within(row).getByText("400.000")).toBeInTheDocument();
    expect(within(row).getByText("330.000 – 390.000")).toBeInTheDocument();
    expect(within(row).getByText("0,010")).toBeInTheDocument();
    expect(within(row).getByRole("img")).toHaveAccessibleName(texts.check.failed);
    const table = row.closest("table") as HTMLElement;
    const mean = within(table).getByText(texts.ppc.names.mean).closest("tr") as HTMLElement;
    expect(within(mean).getByRole("img")).toHaveAccessibleName(texts.check.passed);
    // One sentence, for the one statistic the model misses: a monthly model's months.
    expect(screen.getAllByTestId("ppc-failure")).toHaveLength(1);
    expect(screen.getByTestId("ppc-failure")).toHaveTextContent(
      texts.ppc.fail.min.above.replace("{{periods}}", texts.ppc.periods.month),
    );
    expect(screen.getByText(texts.ppc.reading)).toBeInTheDocument();
  });

  it("draws the residuals' autocorrelation and says the coverage", async () => {
    stubBayes();
    renderAppAt(paths.bayesianModels);

    expect(await screen.findAllByTestId("acf-bar")).toHaveLength(2);
    expect(screen.getByTestId("ljung-box")).toHaveTextContent(
      `Ljung-Box con 1 rezagos: p = 0,192. ✓ ${texts.residuals.independent}`,
    );
    const [check94, check90] = screen.getAllByTestId("coverage-check");
    expect(check94).toHaveTextContent(
      "Intervalo del 94 %: 87,5 % (esperable entre 84,5 % y 100,0 % con 24 periodos)",
    );
    expect(within(check90 as HTMLElement).getByRole("img")).toHaveAccessibleName(
      texts.check.passed,
    );
    expect(screen.getByTestId("coverage")).toHaveTextContent(
      "De 24 pronósticos de validación, el consumo real cayó dentro del intervalo del 94 % en el 87,5 %",
    );
    expect(screen.getByText(texts.residuals.note)).toBeInTheDocument();
  });

  it("says when the errors are autocorrelated and an interval covers too little", async () => {
    stubBayes(() =>
      json({
        ...orec,
        residuals: { ...orec.residuals, ljung_box_p: 0.01, independent: false },
        metrics: {
          ...orec.metrics,
          coverage_checks: [
            {
              mass: 0.94,
              share: 0.7,
              periods: 24,
              low: 0.845,
              high: 1,
              passed: false,
              side: "below",
            },
            orec.metrics.coverage_checks[1],
          ],
        },
      }),
    );
    renderAppAt(paths.bayesianModels);

    expect(await screen.findByTestId("ljung-box")).toHaveTextContent(texts.residuals.dependent);
    expect(
      screen.getByText(texts.residuals.coverageFail.below.replace("{{mass}}", "94")),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(texts.residuals.coverageFail.below.replace("{{mass}}", "90")),
    ).toBeNull();
  });

  it("compares itself with the least-squares model", async () => {
    stubBayes();
    renderAppAt(paths.bayesianModels);

    const table = await screen.findByTestId("comparison");
    const wape = within(table).getByText(texts.comparison.wape).closest("tr") as HTMLElement;
    expect(within(wape).getByText("4,89 %")).toBeInTheDocument();
    expect(within(wape).getByText("4,91 %")).toBeInTheDocument();
    const coverage = within(table)
      .getByText(texts.comparison.coverage94)
      .closest("tr") as HTMLElement;
    expect(within(coverage).getByText("—")).toBeInTheDocument();
    expect(within(table).getByText("6.000 [−5.280; 17.280]")).toBeInTheDocument();
    expect(screen.getByText(texts.comparison.dominated)).toBeInTheDocument();
  });
});

describe("when there is nothing to show", () => {
  it("says so when no Bayesian model has been trained", async () => {
    stubBayes(undefined, []);
    renderAppAt(paths.bayesianModels);

    expect(await screen.findByText(texts.empty)).toBeInTheDocument();
  });

  it("says a model's files are missing or altered when the API answers 503", async () => {
    stubBayes(() => json({ code: "posterior_unavailable" }, 503));
    renderAppAt(paths.bayesianModels);

    expect(await screen.findByText(texts.unavailable)).toBeInTheDocument();
  });
});
