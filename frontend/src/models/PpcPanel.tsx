// The posterior predictive check: does data simulated from the model look
// like the data it learned from? A chart of the real consumption's
// distribution (a line) over where 94 % of the simulated ones fall (a band)
// and their mean (dashed); then four statistics side by side, the real one,
// the simulated mean and range, the Bayesian p and its verdict, with one
// sentence for each statistic the model does not reproduce. Every curve,
// figure and verdict is the API's.
import { Stack, Table, Text, Title } from "@mantine/core";
import { useId } from "react";
import { useTranslation } from "react-i18next";

import type { Ppc } from "../api/bayesianModels";
import type { Granularity } from "../api/models";
import { Panel } from "../components/Panel";
import { CheckMark } from "./CheckMark";
import { formatNumber } from "./format";
import classes from "./models.module.css";
import { linear, pathThrough } from "./svgPaths";
import { ppcFailure, ppcStatisticName } from "./texts";

export const PPC_WIDTH = 480;
export const PPC_HEIGHT = 180;
const MARGIN = { top: 10, right: 12, bottom: 24, left: 12 } as const;

/** Where everything goes, in the drawing's units. Exported for its test. */
export function ppcGeometry(density: Ppc["density"]) {
  const xs = density.x;
  const peak = Math.max(...density.observed, ...density.replicated_high, 0) || 1;
  const x = linear(Math.min(...xs), Math.max(...xs), MARGIN.left, PPC_WIDTH - MARGIN.right);
  const y = linear(0, peak, PPC_HEIGHT - MARGIN.bottom, MARGIN.top);
  const along = (values: number[]) =>
    xs.map((at, index) => [x(at), y(values[index] ?? 0)] as [number, number]);
  const upper = along(density.replicated_high);
  const lower = along(density.replicated_low).reverse();
  return {
    x,
    baseline: PPC_HEIGHT - MARGIN.bottom,
    observed: pathThrough(along(density.observed)),
    replicated: pathThrough(along(density.replicated_mean)),
    band: xs.length > 0 ? `${pathThrough([...upper, ...lower])} Z` : "",
    low: Math.min(...xs),
    high: Math.max(...xs),
  };
}

interface PpcPanelProps {
  ppc: Ppc;
  unit: string;
  granularity: Granularity;
}

export function PpcPanel({ ppc, unit, granularity }: PpcPanelProps) {
  const { t } = useTranslation();
  const titleId = useId();
  const geometry = ppcGeometry(ppc.density);
  const periods = t(`models.bayes.ppc.periods.${granularity}`);
  const failures = ppc.statistics.flatMap((statistic) =>
    statistic.side === null ? [] : [ppcFailure(t, statistic.name, statistic.side, periods)],
  );

  return (
    <Panel h="100%">
      <Stack gap="sm">
        <Title order={3} size="h5">
          {t("models.bayes.ppc.heading")}
        </Title>
        <Text size="xs" c="var(--ce-text-muted)">
          {t("models.bayes.ppc.explain")}
        </Text>
        <div className={classes.chart}>
          <svg viewBox={`0 0 ${PPC_WIDTH} ${PPC_HEIGHT}`} role="img" aria-labelledby={titleId}>
            <title id={titleId}>{t("models.bayes.ppc.label")}</title>
            <line
              className={classes.gridLine}
              x1={geometry.x(geometry.low)}
              x2={geometry.x(geometry.high)}
              y1={geometry.baseline}
              y2={geometry.baseline}
            />
            <path className={classes.band} d={geometry.band} />
            <path className={classes.validationLine} d={geometry.replicated} />
            <path className={classes.actualLine} d={geometry.observed} />
            <text className={classes.axisText} x={geometry.x(geometry.low)} y={PPC_HEIGHT - 6}>
              {formatNumber(geometry.low, 0)} {unit}
            </text>
            <text
              className={classes.axisText}
              x={geometry.x(geometry.high)}
              y={PPC_HEIGHT - 6}
              textAnchor="end"
            >
              {formatNumber(geometry.high, 0)} {unit}
            </text>
          </svg>
          <ul className={classes.legend}>
            <li data-series="actual">{t("models.bayes.ppc.observed")}</li>
            <li data-series="validation">{t("models.bayes.ppc.replicated")}</li>
            <li data-series="band">{t("models.bayes.ppc.band")}</li>
          </ul>
        </div>
        <Table.ScrollContainer minWidth={460}>
          <Table className={classes.terms} verticalSpacing={6}>
            <Table.Thead>
              <Table.Tr>
                <Table.Th>{t("models.bayes.ppc.statistic")}</Table.Th>
                <Table.Th data-numeric>{t("models.bayes.ppc.observed")}</Table.Th>
                <Table.Th data-numeric>{t("models.bayes.ppc.replicated")}</Table.Th>
                <Table.Th data-numeric>{t("models.bayes.ppc.range")}</Table.Th>
                <Table.Th data-numeric>{t("models.bayes.ppc.p")}</Table.Th>
                <Table.Th data-numeric>{t("models.bayes.ppc.result")}</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {ppc.statistics.map((statistic) => (
                <Table.Tr key={statistic.name}>
                  <Table.Td>{ppcStatisticName(t, statistic.name)}</Table.Td>
                  <Table.Td data-numeric>{formatNumber(statistic.observed, 0)}</Table.Td>
                  <Table.Td data-numeric>{formatNumber(statistic.replicated_mean, 0)}</Table.Td>
                  <Table.Td data-numeric>
                    {formatNumber(statistic.replicated_low, 0)} –{" "}
                    {formatNumber(statistic.replicated_high, 0)}
                  </Table.Td>
                  <Table.Td data-numeric>{formatNumber(statistic.p_value, 3)}</Table.Td>
                  <Table.Td data-numeric>
                    <CheckMark passed={statistic.passed} />
                  </Table.Td>
                </Table.Tr>
              ))}
            </Table.Tbody>
          </Table>
        </Table.ScrollContainer>
        {failures.map((failure) => (
          <Text size="sm" className={classes.densityNote} key={failure} data-testid="ppc-failure">
            {failure}
          </Text>
        ))}
        <Text size="xs" c="var(--ce-text-muted)">
          {t("models.bayes.ppc.reading")}
        </Text>
      </Stack>
    </Panel>
  );
}
