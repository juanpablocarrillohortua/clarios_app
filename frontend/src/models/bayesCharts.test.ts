// Where the Bayesian page's hand-drawn charts put things: a density's HDI
// shaded only between its ends, the prior on the same axes, zero shown only
// when it is in view; the autocorrelation's bars on either side of zero
// inside a symmetric band; the predictive check's band closed around its
// mean; and the trend chart's band taken from each period's own interval.
import { describe, expect, it } from "vitest";

import type { BayesParameter, Ppc, Residuals } from "../api/bayesianModels";
import { DENSITY_WIDTH, densityGeometry } from "./CoefficientDensities";
import { chartGeometry } from "./ForecastChart";
import { ppcGeometry } from "./PpcPanel";
import { acfGeometry } from "./ResidualsPanel";
import { heightAt } from "./svgPaths";

const parameter: BayesParameter = {
  name: "dias",
  mean: 6000,
  median: 6000,
  sd: 6000,
  hdi_low: -5000,
  hdi_high: 17000,
  prob_positive: 0.84,
  excludes_zero: false,
  ols: 6200,
  density: { x: [-12000, -6000, 0, 6000, 12000, 18000, 24000], y: [1, 2, 4, 6, 4, 2, 1] },
  prior_density: {
    x: [-12000, -6000, 0, 6000, 12000, 18000, 24000],
    y: [0.01, 0.01, 0.01, 0.01, 0.01, 0.01, 0.01],
  },
  prior_sd: 10,
};

/** The x of every point of an SVG path. */
function xsOf(path: string): number[] {
  return [...path.matchAll(/[ML](-?[\d.]+),/g)].map((match) => Number(match[1]));
}

describe("a coefficient's density", () => {
  it("shades the HDI between its two ends only", () => {
    const geometry = densityGeometry(parameter);
    const xs = xsOf(geometry.hdi);

    expect(Math.min(...xs)).toBeCloseTo(geometry.x(-5000), 0);
    expect(Math.max(...xs)).toBeCloseTo(geometry.x(17000), 0);
    expect(geometry.hdi.endsWith("Z")).toBe(true);
  });

  it("marks zero and the least-squares value when they are in view", () => {
    const geometry = densityGeometry(parameter);

    expect(geometry.zeroX).toBeCloseTo(geometry.x(0));
    expect(geometry.olsX).toBeCloseTo(geometry.x(6200));
    expect(geometry.x(24000)).toBeLessThanOrEqual(DENSITY_WIDTH);
    expect(geometry.zeroLabelled).toBe(true);
  });

  it("keeps the zero line but not its label when zero sits by an end of the axis", () => {
    const geometry = densityGeometry({
      ...parameter,
      density: { x: [-18000, -12000, -6000, 0, 800], y: [1, 3, 4, 2, 1] },
      ols: -8700,
    });

    expect(geometry.zeroX).not.toBeNull();
    expect(geometry.zeroLabelled).toBe(false);
  });

  it("leaves zero out when the whole posterior is on one side", () => {
    const geometry = densityGeometry({
      ...parameter,
      density: { x: [4, 4.5, 5, 5.5, 6], y: [1, 2, 3, 2, 1] },
      prior_density: null,
      ols: 5,
    });

    expect(geometry.zeroX).toBeNull();
    expect(geometry.prior).toBe("");
    expect(geometry.priorFlat).toBe(false);
  });

  it("draws the prior on the posterior's axes, and calls a prior far below its peak flat", () => {
    const geometry = densityGeometry(parameter);

    expect(xsOf(geometry.prior)).toHaveLength(7);
    expect(geometry.priorFlat).toBe(true);
    // A prior as tall as the posterior is not flat, and sets the axis.
    const tall = densityGeometry({
      ...parameter,
      prior_density: { x: parameter.density.x, y: [8, 8, 8, 8, 8, 8, 8] },
    });
    expect(tall.priorFlat).toBe(false);
    expect(tall.y(8)).toBeLessThan(tall.y(6));
    expect(tall.y(6)).toBeGreaterThan(densityGeometry(parameter).y(6));
  });

  it("reads a curve's height between two grid points", () => {
    expect(heightAt([0, 10], [0, 4], 5)).toBe(2);
    expect(heightAt([0, 10], [0, 4], 20)).toBe(0);
  });
});

describe("the residuals' autocorrelation", () => {
  const residuals: Residuals = {
    periods: [],
    residuals: [],
    acf_lags: [1, 2, 3],
    acf: [0.4, -0.2, 0.05],
    band: 0.3,
    ljung_box_lags: 3,
    ljung_box_stat: 4,
    ljung_box_p: 0.2,
    ljung_box_alpha: 0.05,
    independent: true,
  };

  it("draws a bar above zero for a positive value and below for a negative one", () => {
    const geometry = acfGeometry(residuals);
    const [first, second] = geometry.bars;

    expect(first?.y).toBeCloseTo(geometry.y(0.4));
    expect((first?.y ?? 0) + (first?.height ?? 0)).toBeCloseTo(geometry.zero);
    expect(second?.y).toBeCloseTo(geometry.zero);
    expect((second?.y ?? 0) + (second?.height ?? 0)).toBeCloseTo(geometry.y(-0.2));
    expect(geometry.bars.map((bar) => bar.lag)).toEqual([1, 2, 3]);
  });

  it("puts the band symmetrically around zero, with room for the tallest bar", () => {
    const geometry = acfGeometry(residuals);

    expect(geometry.zero - geometry.bandHigh).toBeCloseTo(geometry.bandLow - geometry.zero);
    expect(geometry.reach).toBeGreaterThan(0.4);
  });
});

describe("the predictive check", () => {
  it("closes the simulations' band around the real distribution", () => {
    const density: Ppc["density"] = {
      x: [1, 2, 3],
      observed: [0.2, 0.5, 0.2],
      replicated_mean: [0.2, 0.4, 0.2],
      replicated_low: [0.1, 0.3, 0.1],
      replicated_high: [0.3, 0.6, 0.3],
    };
    const geometry = ppcGeometry(density);

    expect(xsOf(geometry.band)).toHaveLength(6);
    expect(geometry.band.endsWith("Z")).toBe(true);
    expect(xsOf(geometry.observed)).toHaveLength(3);
  });
});

describe("the trend chart with a band per period", () => {
  it("takes each validated period's own interval, and holds it in the scale", () => {
    const history = [
      { period: "2026-05-01", actual: 450, predicted: null, inputs: {}, low: null, high: null },
      { period: "2026-06-01", actual: 500, predicted: 490, inputs: {}, low: 300, high: 700 },
    ];
    const geometry = chartGeometry(history, 10, null, (point) =>
      point.low === null || point.high === null ? null : [point.low, point.high],
    );

    expect(geometry.scale.min).toBeLessThanOrEqual(300);
    expect(geometry.scale.max).toBeGreaterThanOrEqual(700);
    // One validated period: one point above and one below, closed.
    expect(geometry.band.match(/[ML]/g)).toHaveLength(2);
  });
});
