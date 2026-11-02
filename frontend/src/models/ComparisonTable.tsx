// The least-squares model of the "Aprendizaje automático" page beside its
// Bayesian counterpart, on the same validation: errors, coverage of their
// intervals, and every coefficient (the posterior mean with its interval,
// and the least-squares estimate). A dash where a model has no such figure.
import { Stack, Table, Text, Title } from "@mantine/core";
import { useTranslation } from "react-i18next";

import type { BayesModelDetail } from "../api/bayesianModels";
import type { ModelMetrics } from "../api/models";
import { Panel } from "../components/Panel";
import { formatNumber, formatPercent, formatShare } from "./format";
import classes from "./models.module.css";
import { featureLabel } from "./texts";

const NONE = "—";

export function ComparisonTable({ model }: { model: BayesModelDetail }) {
  const { t } = useTranslation();
  const comparison = model.comparison;
  const metric = (
    name: string,
    write: (metrics: ModelMetrics) => string,
  ): [string, string, string] => [
    name,
    write(comparison.least_squares),
    write(comparison.bayesian),
  ];
  const rows: [string, string, string][] = [
    metric(t("models.bayes.comparison.wape"), (item) => formatPercent(item.validation_wape)),
    metric(
      t("models.bayes.comparison.mae"),
      (item) => `${formatNumber(item.validation_mae, 0)} ${model.unit}`,
    ),
    metric(t("models.bayes.comparison.mase"), (item) => formatNumber(item.validation_mase, 2)),
    metric(t("models.bayes.comparison.r2"), (item) => formatNumber(item.validation_r2, 2)),
    [
      t("models.bayes.comparison.coverage90"),
      formatShare(comparison.least_squares_coverage_90),
      formatShare(comparison.bayesian_coverage_90),
    ],
    [t("models.bayes.comparison.coverage94"), NONE, formatShare(comparison.bayesian_coverage_94)],
  ];
  const dominated = model.sensitivity?.data_dominated ?? true;

  return (
    <Panel>
      <Stack gap="sm">
        <Title order={3} size="h5">
          {t("models.bayes.comparison.heading")}
        </Title>
        <Table.ScrollContainer minWidth={480}>
          <Table className={classes.terms} verticalSpacing={6} data-testid="comparison">
            <Table.Thead>
              <Table.Tr>
                <Table.Th>{t("models.bayes.comparison.metric")}</Table.Th>
                <Table.Th data-numeric>{t("models.bayes.comparison.ml")}</Table.Th>
                <Table.Th data-numeric>{t("models.bayes.comparison.bayes")}</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {rows.map(([name, leastSquares, bayesian]) => (
                <Table.Tr key={name}>
                  <Table.Td>{name}</Table.Td>
                  <Table.Td data-numeric>{leastSquares}</Table.Td>
                  <Table.Td data-numeric>{bayesian}</Table.Td>
                </Table.Tr>
              ))}
              <Table.Tr>
                <Table.Th colSpan={3}>{t("models.bayes.comparison.coefficients")}</Table.Th>
              </Table.Tr>
              {comparison.coefficients.map((item) => (
                <Table.Tr key={item.name}>
                  <Table.Td>{featureLabel(t, item.name)}</Table.Td>
                  <Table.Td data-numeric>
                    {item.least_squares === null ? NONE : formatNumber(item.least_squares)}
                  </Table.Td>
                  <Table.Td data-numeric>
                    {t("models.bayes.comparison.hdiCell", {
                      mean: formatNumber(item.bayesian_mean),
                      low: formatNumber(item.hdi_low),
                      high: formatNumber(item.hdi_high),
                    })}
                  </Table.Td>
                </Table.Tr>
              ))}
            </Table.Tbody>
          </Table>
        </Table.ScrollContainer>
        <Text size="xs" c="var(--ce-text-muted)">
          {t(
            dominated
              ? "models.bayes.comparison.dominated"
              : "models.bayes.comparison.notDominated",
          )}
        </Text>
      </Stack>
    </Panel>
  );
}
