// Whether the sampler can be trusted: a badge that says so in a word, then
// the three checks (R-hat, ESS, divergences) against their limits, for the
// final fit and for the worst fold of the validation. Under them, the
// approximate cross-validation (LOO and WAIC, with the Pareto k counts) and
// how far a tight prior moves the posterior. Every verdict (each check, each
// fit) is the API's, shown as a mark beside its value, never colour alone,
// with one sentence for each check that failed; the app compares nothing
// with the limits itself.
import { Stack, Table, Text, Title } from "@mantine/core";
import { useTranslation } from "react-i18next";

import type { BayesModelDetail, Diagnostics } from "../api/bayesianModels";
import { Panel } from "../components/Panel";
import { CheckMark } from "./CheckMark";
import { formatNumber, formatTick } from "./format";
import classes from "./models.module.css";

const PASS = "✓";
const FAIL = "✕";

export function DiagnosticsBadge({ passed }: { passed: boolean }) {
  const { t } = useTranslation();
  return (
    <span className={classes.badge} data-passed={passed} data-testid="diagnostics-badge">
      {passed ? PASS : FAIL}{" "}
      {t(passed ? "models.bayes.diagnostics.passed" : "models.bayes.diagnostics.failed")}
    </span>
  );
}

/** One convergence check: its key in es.json, its limit, and how to read it off a fit. */
interface Row {
  check: "rHat" | "essBulk" | "essTail" | "divergences";
  limit: string;
  value: (item: Diagnostics) => string;
  passed: (item: Diagnostics) => boolean;
}

export function DiagnosticsPanel({ model }: { model: BayesModelDetail }) {
  const { t } = useTranslation();
  const { final, worst_fold: fold, failed_folds: failed, thresholds } = model.convergence;
  const passed = model.converged;
  const rows: Row[] = [
    {
      check: "rHat",
      limit: `≤ ${formatNumber(thresholds.max_r_hat, 2)}`,
      value: (item) => formatNumber(item.max_r_hat, 3),
      passed: (item) => item.r_hat_passed,
    },
    {
      check: "essBulk",
      limit: `≥ ${formatNumber(thresholds.min_ess, 0)}`,
      value: (item) => formatNumber(item.min_ess_bulk, 0),
      passed: (item) => item.ess_bulk_passed,
    },
    {
      check: "essTail",
      limit: `≥ ${formatNumber(thresholds.min_ess, 0)}`,
      value: (item) => formatNumber(item.min_ess_tail, 0),
      passed: (item) => item.ess_tail_passed,
    },
    {
      check: "divergences",
      limit: `≤ ${formatNumber(thresholds.max_divergences, 0)}`,
      value: (item) => formatNumber(item.divergences, 0),
      passed: (item) => item.divergences_passed,
    },
  ];
  const fits = [
    { fit: t("models.bayes.diagnostics.fit.final"), item: final },
    { fit: t("models.bayes.diagnostics.fit.fold"), item: fold },
  ];
  const failures = rows.flatMap((row) =>
    fits
      .filter(({ item }) => !row.passed(item))
      .map(({ fit }) => t(`models.bayes.diagnostics.fail.${row.check}`, { fit })),
  );
  const verdict = (item: Diagnostics) => (
    <>
      <CheckMark passed={item.passed} />{" "}
      {t(item.passed ? "models.bayes.diagnostics.passed" : "models.bayes.diagnostics.failed")}
    </>
  );
  const loo = model.loo;
  const sensitivity = model.sensitivity;

  return (
    <Panel h="100%">
      <Stack gap="sm">
        <div className={classes.headingRow}>
          <Title order={3} size="h5">
            {t("models.bayes.diagnostics.heading")}
          </Title>
          <DiagnosticsBadge passed={passed} />
        </div>
        <Text size="xs" c="var(--ce-text-muted)">
          {t("models.bayes.diagnostics.explain", {
            chains: model.sampling.chains,
            draws: formatNumber(model.sampling.draws, 0),
          })}
        </Text>
        <Table.ScrollContainer minWidth={420}>
          <Table className={classes.terms} verticalSpacing={6}>
            <Table.Thead>
              <Table.Tr>
                <Table.Th>{t("models.bayes.diagnostics.check")}</Table.Th>
                <Table.Th data-numeric>{t("models.bayes.diagnostics.limit")}</Table.Th>
                <Table.Th data-numeric>{t("models.bayes.diagnostics.final")}</Table.Th>
                <Table.Th data-numeric>{t("models.bayes.diagnostics.folds")}</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {rows.map(({ check, limit, value, passed: within }) => (
                <Table.Tr key={check}>
                  <Table.Td>{t(`models.bayes.diagnostics.${check}`)}</Table.Td>
                  <Table.Td data-numeric>{limit}</Table.Td>
                  {[final, fold].map((item, index) => (
                    <Table.Td data-numeric key={index === 0 ? "final" : "fold"}>
                      {value(item)} <CheckMark passed={within(item)} />
                    </Table.Td>
                  ))}
                </Table.Tr>
              ))}
              <Table.Tr data-total>
                <Table.Td>{t("models.bayes.diagnostics.verdict")}</Table.Td>
                <Table.Td />
                <Table.Td data-numeric>{verdict(final)}</Table.Td>
                <Table.Td data-numeric>{verdict(fold)}</Table.Td>
              </Table.Tr>
            </Table.Tbody>
          </Table>
        </Table.ScrollContainer>
        {failures.map((failure) => (
          <Text size="sm" className={classes.densityNote} key={failure}>
            {failure}
          </Text>
        ))}
        {failed.length > 0 && (
          <Text size="sm" className={classes.densityNote}>
            {t("models.bayes.diagnostics.failedFolds", {
              periods: failed.map((period) => formatTick(period, model.granularity)).join(", "),
            })}
          </Text>
        )}
        <Text size="xs" c="var(--ce-text-muted)">
          {t("models.bayes.diagnostics.traces")}
        </Text>
        <Text size="sm" c="var(--ce-text-secondary)" className={classes.numbers}>
          {t("models.bayes.diagnostics.loo", {
            elpd: formatNumber(loo.elpd_loo, 1),
            se: formatNumber(loo.se_loo, 1),
            waic: formatNumber(loo.elpd_waic, 1),
            seWaic: formatNumber(loo.se_waic, 1),
            good: loo.pareto_k_good,
            threshold: formatNumber(loo.pareto_k_threshold, 1),
            bad: loo.pareto_k_bad,
            veryBad: loo.pareto_k_very_bad,
          })}
        </Text>
        <Text size="xs" c="var(--ce-text-muted)">
          {t("models.bayes.diagnostics.looHint")}
        </Text>
        {sensitivity && (
          <Text size="sm" c="var(--ce-text-secondary)" data-testid="sensitivity">
            {t(
              sensitivity.data_dominated
                ? "models.bayes.diagnostics.dominated"
                : "models.bayes.diagnostics.notDominated",
              {
                shift: formatNumber(sensitivity.max_shift_in_sd, 2),
                limit: formatNumber(sensitivity.shift_limit, 1),
              },
            )}
          </Text>
        )}
      </Stack>
    </Panel>
  );
}
