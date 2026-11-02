// What the model believes about each parameter, one small chart apiece: the
// posterior density, its 94 % highest-density interval shaded under the
// curve, the prior on the same axes (dashed), a mark at the least-squares
// value, and the zero line when zero is in view. Under each chart, its mean,
// its interval and P(β > 0); a coefficient whose interval holds zero says,
// in words, that the data cannot tell its sign.
//
// Both densities are the API's, on the API's grid; the axes are shared so
// that a diffuse prior reads as what it is: almost flat.
import { SimpleGrid, Stack, Text, Title } from "@mantine/core";
import { useId } from "react";
import { useTranslation } from "react-i18next";

import type { BayesParameter } from "../api/bayesianModels";
import { Panel } from "../components/Panel";
import { formatNumber } from "./format";
import classes from "./models.module.css";
import { heightAt, linear, pathThrough } from "./svgPaths";
import { featureLabel } from "./texts";

export const DENSITY_WIDTH = 320;
export const DENSITY_HEIGHT = 120;
const MARGIN = { top: 8, right: 10, bottom: 22, left: 10 } as const;
/** How near an end label (in the drawing's units) the zero label may come before it is left out. */
const LABEL_GAP = 40;
/** Below this share of the posterior's peak, the prior reads as flat. */
const FLAT_SHARE = 0.05;

/** Where everything goes, in the drawing's units. Exported for its test. */
export function densityGeometry(parameter: BayesParameter) {
  const { x: xs, y: ys } = parameter.density;
  const prior = parameter.prior_density;
  const low = Math.min(...xs, parameter.ols ?? Number.POSITIVE_INFINITY);
  const high = Math.max(...xs, parameter.ols ?? Number.NEGATIVE_INFINITY);
  const posteriorPeak = Math.max(...ys, 0);
  const inView = prior
    ? prior.x
        .map((at, index) => ({ at, height: prior.y[index] ?? 0 }))
        .filter(({ at }) => at >= low && at <= high)
    : [];
  const priorPeak = Math.max(0, ...inView.map(({ height }) => height));
  const peak = Math.max(posteriorPeak, priorPeak) || 1;
  const baseline = DENSITY_HEIGHT - MARGIN.bottom;
  const x = linear(low, high, MARGIN.left, DENSITY_WIDTH - MARGIN.right);
  const y = linear(0, peak, baseline, MARGIN.top);

  const curve = xs.map((at, index) => [x(at), y(ys[index] ?? 0)] as [number, number]);
  const area = (points: [number, number][]) =>
    points.length === 0
      ? ""
      : `${pathThrough([[points[0]?.[0] ?? 0, baseline], ...points, [points.at(-1)?.[0] ?? 0, baseline]])} Z`;
  const hdi: [number, number][] = [
    [x(parameter.hdi_low), y(heightAt(xs, ys, parameter.hdi_low))],
    ...xs.flatMap((at, index) =>
      at > parameter.hdi_low && at < parameter.hdi_high
        ? [[x(at), y(ys[index] ?? 0)] as [number, number]]
        : [],
    ),
    [x(parameter.hdi_high), y(heightAt(xs, ys, parameter.hdi_high))],
  ];

  return {
    x,
    y,
    baseline,
    low,
    high,
    curve: pathThrough(curve),
    area: area(curve),
    hdi: area(hdi),
    prior: inView.length > 1 ? pathThrough(inView.map(({ at, height }) => [x(at), y(height)])) : "",
    priorFlat: prior !== null && priorPeak < posteriorPeak * FLAT_SHARE,
    olsX: parameter.ols === null ? null : x(parameter.ols),
    zeroX: low <= 0 && high >= 0 ? x(0) : null,
    zeroLabelled: low <= 0 && high >= 0 && x(0) - x(low) > LABEL_GAP && x(high) - x(0) > LABEL_GAP,
  };
}

interface CoefficientDensitiesProps {
  intercept: BayesParameter;
  coefficients: BayesParameter[];
  sigma: BayesParameter;
  mass: number;
}

export function CoefficientDensities({
  intercept,
  coefficients,
  sigma,
  mass,
}: CoefficientDensitiesProps) {
  const { t } = useTranslation();
  const percent = formatNumber(mass * 100, 0);
  const priorFlat = [...coefficients, sigma].some(
    (parameter) => densityGeometry(parameter).priorFlat,
  );
  return (
    <Panel>
      <Stack gap="sm">
        <Title order={3} size="h5">
          {t("models.bayes.density.heading")}
        </Title>
        <Text size="xs" c="var(--ce-text-muted)">
          {t("models.bayes.density.hint", { mass: percent })}
        </Text>
        <SimpleGrid cols={{ base: 1, sm: 2, lg: 3 }} spacing="lg">
          {coefficients.map((parameter) => (
            <CoefficientDensity key={parameter.name} parameter={parameter} mass={mass} sign />
          ))}
          <CoefficientDensity parameter={intercept} mass={mass} />
          <CoefficientDensity parameter={sigma} mass={mass} />
        </SimpleGrid>
        <ul className={classes.legend}>
          <li data-series="posterior">{t("models.bayes.density.posterior")}</li>
          <li data-series="hdi">{t("models.bayes.density.hdi", { mass: percent })}</li>
          <li data-series="prior">{t("models.bayes.density.prior")}</li>
          <li data-series="ols">{t("models.bayes.density.ols")}</li>
        </ul>
        {priorFlat && (
          <Text size="xs" c="var(--ce-text-muted)">
            {t("models.bayes.density.priorFlat")}
          </Text>
        )}
      </Stack>
    </Panel>
  );
}

interface CoefficientDensityProps {
  parameter: BayesParameter;
  mass: number;
  /** A variable's coefficient, whose sign matters: says so when its interval holds zero. */
  sign?: boolean;
}

export function CoefficientDensity({ parameter, mass, sign = false }: CoefficientDensityProps) {
  const { t } = useTranslation();
  const titleId = useId();
  const geometry = densityGeometry(parameter);
  const name = featureLabel(t, parameter.name);
  const percent = formatNumber(mass * 100, 0);
  const holdsZero = sign && !parameter.excludes_zero;

  return (
    <figure className={classes.density} data-testid={`density-${parameter.name}`}>
      <Text component="figcaption" size="sm" fw={600}>
        {name}
      </Text>
      <svg viewBox={`0 0 ${DENSITY_WIDTH} ${DENSITY_HEIGHT}`} role="img" aria-labelledby={titleId}>
        <title id={titleId}>{t("models.bayes.density.label", { name, mass: percent })}</title>
        <line
          className={classes.gridLine}
          x1={geometry.x(geometry.low)}
          x2={geometry.x(geometry.high)}
          y1={geometry.baseline}
          y2={geometry.baseline}
        />
        <path className={classes.densityArea} d={geometry.area} />
        <path className={classes.densityHdi} d={geometry.hdi} />
        <path className={classes.densityCurve} d={geometry.curve} />
        {geometry.prior && <path className={classes.densityPrior} d={geometry.prior} />}
        {geometry.zeroX !== null && (
          <line
            className={classes.densityZero}
            x1={geometry.zeroX}
            x2={geometry.zeroX}
            y1={geometry.y(0)}
            y2={8}
          />
        )}
        {geometry.olsX !== null && (
          <line
            className={classes.densityOls}
            data-testid="ols-mark"
            x1={geometry.olsX}
            x2={geometry.olsX}
            y1={geometry.baseline + 4}
            y2={8}
          />
        )}
        <text className={classes.axisText} x={geometry.x(geometry.low)} y={DENSITY_HEIGHT - 6}>
          {formatNumber(geometry.low)}
        </text>
        <text
          className={classes.axisText}
          x={geometry.x(geometry.high)}
          y={DENSITY_HEIGHT - 6}
          textAnchor="end"
        >
          {formatNumber(geometry.high)}
        </text>
        {geometry.zeroX !== null && geometry.zeroLabelled && (
          <text
            className={classes.axisText}
            x={geometry.zeroX}
            y={DENSITY_HEIGHT - 6}
            textAnchor="middle"
          >
            0
          </text>
        )}
      </svg>
      <dl className={classes.densityFacts}>
        <dt>{t("models.bayes.density.mean")}</dt>
        <dd>{formatNumber(parameter.mean)}</dd>
        <dt>{t("models.bayes.density.hdi", { mass: percent })}</dt>
        <dd>
          {t("models.bayes.density.hdiRange", {
            low: formatNumber(parameter.hdi_low),
            high: formatNumber(parameter.hdi_high),
          })}
        </dd>
        {sign && (
          <>
            <dt>{t("models.bayes.density.probPositive")}</dt>
            <dd>{formatNumber(parameter.prob_positive, 3)}</dd>
          </>
        )}
        {parameter.ols !== null && (
          <>
            <dt>{t("models.bayes.density.ols")}</dt>
            <dd>{formatNumber(parameter.ols)}</dd>
          </>
        )}
      </dl>
      {holdsZero && (
        <Text size="xs" className={classes.densityNote} data-testid="holds-zero">
          {t("models.bayes.density.includesZero")}
        </Text>
      )}
    </figure>
  );
}
