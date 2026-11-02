// The errors of the final fit, and whether one period's error foretells the
// next: one bar per lag of the residuals' autocorrelation, between dashed
// lines at ±1.96/√n, with the Ljung-Box test under it. Beside it, how often
// the real consumption fell inside the validation's intervals, and a note on
// what autocorrelated errors do to those intervals. Every value and every
// verdict (Ljung-Box, each interval's coverage) is the API's, shown as a
// mark with a sentence; the app compares none of them with a limit.
import { Grid, Stack, Text, Title } from "@mantine/core";
import { useId } from "react";
import { useTranslation } from "react-i18next";

import type { BayesMetrics, Residuals } from "../api/bayesianModels";
import { Panel } from "../components/Panel";
import { CheckMark } from "./CheckMark";
import { formatNumber, formatP, formatShare } from "./format";
import classes from "./models.module.css";
import { linear } from "./svgPaths";

export const ACF_WIDTH = 480;
export const ACF_HEIGHT = 200;
const MARGIN = { top: 12, right: 12, bottom: 28, left: 40 } as const;
/** The axis reaches past the larger of the band and the tallest bar by this share. */
const HEADROOM = 1.25;

/** Where every bar and line goes, in the drawing's units. Exported for its test. */
export function acfGeometry(residuals: Residuals) {
  const reach =
    Math.max(residuals.band, ...residuals.acf.map((value) => Math.abs(value)), 0.1) * HEADROOM;
  const slot = (ACF_WIDTH - MARGIN.left - MARGIN.right) / Math.max(1, residuals.acf.length);
  const y = linear(-reach, reach, ACF_HEIGHT - MARGIN.bottom, MARGIN.top);
  const zero = y(0);
  const bars = residuals.acf.map((value, index) => {
    const top = y(Math.max(value, 0));
    return {
      lag: residuals.acf_lags[index] ?? index + 1,
      value,
      x: MARGIN.left + index * slot + slot * 0.2,
      width: slot * 0.6,
      y: top,
      height: Math.max(0.5, Math.abs(y(value) - zero)),
      centre: MARGIN.left + index * slot + slot / 2,
    };
  });
  return {
    y,
    zero,
    reach,
    bars,
    bandHigh: y(residuals.band),
    bandLow: y(-residuals.band),
    left: MARGIN.left,
    right: ACF_WIDTH - MARGIN.right,
  };
}

interface ResidualsPanelProps {
  residuals: Residuals;
  metrics: BayesMetrics;
  unit: string;
}

export function ResidualsPanel({ residuals, metrics, unit }: ResidualsPanelProps) {
  const { t } = useTranslation();
  const titleId = useId();
  const geometry = acfGeometry(residuals);
  const band = formatNumber(residuals.band, 2);

  return (
    <Panel>
      <Grid gap="lg">
        <Grid.Col span={{ base: 12, lg: 7 }}>
          <Stack gap="sm">
            <Title order={3} size="h5">
              {t("models.bayes.residuals.heading")}
            </Title>
            <div className={classes.chart}>
              <svg viewBox={`0 0 ${ACF_WIDTH} ${ACF_HEIGHT}`} role="img" aria-labelledby={titleId}>
                <title id={titleId}>{t("models.bayes.residuals.label")}</title>
                {[geometry.reach / HEADROOM, 0, -geometry.reach / HEADROOM].map((value) => (
                  <text
                    key={value}
                    className={classes.axisText}
                    x={geometry.left - 6}
                    y={geometry.y(value)}
                    textAnchor="end"
                    dominantBaseline="middle"
                  >
                    {formatNumber(value, 2)}
                  </text>
                ))}
                <line
                  className={classes.gridLine}
                  x1={geometry.left}
                  x2={geometry.right}
                  y1={geometry.zero}
                  y2={geometry.zero}
                />
                {geometry.bars.map((bar) => (
                  <g key={bar.lag}>
                    <rect
                      className={classes.acfBar}
                      data-testid="acf-bar"
                      x={bar.x}
                      y={bar.y}
                      width={bar.width}
                      height={bar.height}
                    >
                      <title>{`${t("models.bayes.residuals.lag")} ${bar.lag}: ${formatNumber(bar.value, 2)}`}</title>
                    </rect>
                    <text
                      className={classes.axisText}
                      x={bar.centre}
                      y={ACF_HEIGHT - 10}
                      textAnchor="middle"
                    >
                      {bar.lag}
                    </text>
                  </g>
                ))}
                <line
                  className={classes.acfBand}
                  data-testid="acf-band"
                  x1={geometry.left}
                  x2={geometry.right}
                  y1={geometry.bandHigh}
                  y2={geometry.bandHigh}
                />
                <line
                  className={classes.acfBand}
                  x1={geometry.left}
                  x2={geometry.right}
                  y1={geometry.bandLow}
                  y2={geometry.bandLow}
                />
              </svg>
            </div>
            <Text size="xs" c="var(--ce-text-muted)">
              {t("models.bayes.residuals.explain", { band })}
            </Text>
            <Text
              size="sm"
              c="var(--ce-text-secondary)"
              className={classes.numbers}
              data-testid="ljung-box"
            >
              {t("models.bayes.residuals.ljungBox", {
                lags: residuals.ljung_box_lags,
                p: formatP(residuals.ljung_box_p),
              })}{" "}
              <CheckMark passed={residuals.independent} />{" "}
              {t(
                residuals.independent
                  ? "models.bayes.residuals.independent"
                  : "models.bayes.residuals.dependent",
              )}
            </Text>
          </Stack>
        </Grid.Col>
        <Grid.Col span={{ base: 12, lg: 5 }}>
          <Stack gap="sm">
            <Title order={3} size="h5">
              {t("models.bayes.residuals.coverageHeading")}
            </Title>
            <Text size="sm" c="var(--ce-text-secondary)" data-testid="coverage">
              {t("models.bayes.residuals.coverage", {
                count: metrics.point.validation_periods,
                c94: formatShare(metrics.coverage_94),
                c90: formatShare(metrics.coverage_90),
                ml: formatShare(metrics.ml_coverage_90),
              })}
            </Text>
            {metrics.coverage_checks.map((check) => (
              <Stack gap={2} key={check.mass} data-testid="coverage-check">
                <Text size="sm" c="var(--ce-text-secondary)" className={classes.numbers}>
                  {t("models.bayes.residuals.coverageLine", {
                    mass: formatNumber(check.mass * 100, 0),
                    share: formatShare(check.share),
                    low: formatShare(check.low),
                    high: formatShare(check.high),
                    count: check.periods,
                  })}{" "}
                  <CheckMark passed={check.passed} />
                </Text>
                {check.side !== null && (
                  <Text size="sm" className={classes.densityNote}>
                    {t(`models.bayes.residuals.coverageFail.${check.side}`, {
                      mass: formatNumber(check.mass * 100, 0),
                    })}
                  </Text>
                )}
              </Stack>
            ))}
            <Text size="sm" c="var(--ce-text-secondary)" className={classes.numbers}>
              {t("models.bayes.residuals.width", {
                width: formatNumber(metrics.mean_width_94, 0),
                unit,
              })}
            </Text>
            <Text size="sm" className={classes.note}>
              {t("models.bayes.residuals.note")}
            </Text>
          </Stack>
        </Grid.Col>
      </Grid>
    </Panel>
  );
}
