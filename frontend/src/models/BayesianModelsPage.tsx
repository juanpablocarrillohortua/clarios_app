// "Modelos" → "Bayesianos": the Bayesian counterparts of the energy baseline
// models (ADR 0013). The same three models, with distributions where the
// least-squares page has single numbers. Per model, top to bottom: what it is
// in plain words and its formula; what it believes of each coefficient; a
// scenario, its forecast with the 94 % predictive interval, and that forecast
// against the history; whether the sampler converged and whether the model
// reproduces the data; its errors' autocorrelation and its intervals'
// coverage; and the comparison with the least-squares model.
//
// As on the other tab, the API does every calculation (the forecast is
// arithmetic over the stored posterior draws), the scenario waits a moment
// after the last change, the last forecast stays until the next arrives, and
// the chosen model lives in the address (?modelo=).
import { Box, Button, Grid, SegmentedControl, Skeleton, Stack, Text, Title } from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useSearchParams } from "react-router";

import {
  type BayesHistoryPoint,
  type BayesModelDetail,
  fetchBayesModel,
  fetchBayesModels,
  forecastBayesModel,
} from "../api/bayesianModels";
import { ApiError } from "../api/client";
import type { ForecastInputs } from "../api/models";
import { useSession } from "../auth/Session";
import { Panel } from "../components/Panel";
import { useDelayed } from "../hooks/useDelayed";
import { BayesExplainer } from "./BayesExplainer";
import { BayesFormula } from "./BayesFormula";
import { CoefficientDensities } from "./CoefficientDensities";
import { ComparisonTable } from "./ComparisonTable";
import { DiagnosticsPanel } from "./DiagnosticsPanel";
import { ForecastChart } from "./ForecastChart";
import { formatNumber } from "./format";
import { FORECAST_DELAY_MS } from "./ModelsPage";
import { ModelsTabs } from "./ModelsTabs";
import classes from "./models.module.css";
import { PpcPanel } from "./PpcPanel";
import { ResidualsPanel } from "./ResidualsPanel";
import { ScenarioPanel } from "./ScenarioPanel";
import { modelName } from "./texts";

/** How long a forecast may take before the page says it is on its way. */
const UPDATING_AFTER_MS = 300;

/** A validated period's 94 % predictive interval, the chart's band. */
function predictiveBand(point: BayesHistoryPoint): [number, number] | null {
  return point.low_94 === null || point.high_94 === null ? null : [point.low_94, point.high_94];
}

/** The 503 of a model whose files are missing or altered. */
function isUnavailable(error: unknown): boolean {
  return error instanceof ApiError && error.status === 503;
}

function Failed({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  const { t } = useTranslation();
  return (
    <Panel tone="error">
      <Stack gap="xs" align="flex-start">
        <Text>{isUnavailable(error) ? t("models.bayes.unavailable") : t("models.failed")}</Text>
        <Button variant="light" onClick={onRetry}>
          {t("models.retry")}
        </Button>
      </Stack>
    </Panel>
  );
}

export function BayesianModelsPage() {
  const { t } = useTranslation();
  const { api } = useSession();
  const [search, setSearch] = useSearchParams();

  const models = useQuery({
    queryKey: ["bayesian-models"],
    queryFn: ({ signal }) => fetchBayesModels(api, signal),
    retry: 1,
  });
  const listed = models.data ?? [];
  const asked = search.get("modelo");
  const chosen = listed.find((model) => model.key === asked)?.key ?? listed[0]?.key ?? null;

  function choose(key: string) {
    const next = new URLSearchParams(search);
    next.set("modelo", key);
    setSearch(next, { replace: true });
  }

  return (
    <Box maw={1280}>
      <Stack gap="lg">
        <Stack gap={4}>
          <Title order={2}>{t("models.title")}</Title>
          <ModelsTabs />
          <Text c="var(--ce-text-secondary)" mt="xs">
            {t("models.bayes.intro")}
          </Text>
        </Stack>
        {models.isPending && <Skeleton h={36} maw={480} radius="xl" />}
        {models.isError && <Failed error={models.error} onRetry={() => void models.refetch()} />}
        {models.isSuccess && listed.length === 0 && (
          <Panel tone="info">
            <Text>{t("models.bayes.empty")}</Text>
          </Panel>
        )}
        {chosen && (
          <>
            <SegmentedControl
              aria-label={t("models.picker")}
              data={listed.map((model) => ({ value: model.key, label: modelName(t, model.key) }))}
              value={chosen}
              onChange={choose}
              maw={560}
            />
            <BayesView key={chosen} modelKey={chosen} />
          </>
        )}
      </Stack>
    </Box>
  );
}

function BayesView({ modelKey }: { modelKey: string }) {
  const { t } = useTranslation();
  const { api } = useSession();
  const detail = useQuery({
    queryKey: ["bayesian-model", modelKey],
    queryFn: ({ signal }) => fetchBayesModel(api, modelKey, signal),
    retry: (count, error) => !isUnavailable(error) && count < 1,
  });

  if (detail.isPending) {
    return (
      <Stack gap="md" aria-busy="true">
        <Text c="var(--ce-text-muted)">{t("models.loading")}</Text>
        <Skeleton h={320} radius="md" />
      </Stack>
    );
  }
  if (detail.isError) {
    return <Failed error={detail.error} onRetry={() => void detail.refetch()} />;
  }
  return <BayesModel model={detail.data} />;
}

/** The values a scenario starts from: the API's, for every variable entered. */
function defaultsOf(model: BayesModelDetail): ForecastInputs {
  const inputs: ForecastInputs = {};
  for (const feature of model.features) {
    if (feature.entered && feature.default !== null) inputs[feature.name] = feature.default;
  }
  return inputs;
}

function BayesModel({ model }: { model: BayesModelDetail }) {
  const { t } = useTranslation();
  const { api } = useSession();
  const [inputs, setInputs] = useState<ForecastInputs>(() => defaultsOf(model));
  const [sent] = useDebouncedValue(inputs, FORECAST_DELAY_MS);

  const forecast = useQuery({
    queryKey: ["bayesian-model-forecast", model.key, sent],
    queryFn: ({ signal }) => forecastBayesModel(api, model.key, sent, signal),
    placeholderData: keepPreviousData,
    retry: false,
  });
  const waiting = forecast.isFetching || sent !== inputs;
  const updating = useDelayed(waiting, UPDATING_AFTER_MS);
  const current = forecast.data;
  const mass = formatNumber(model.credible_mass * 100, 0);

  return (
    <Stack gap="lg" className={classes.view}>
      <Grid gap="lg" align="stretch">
        <Grid.Col span={{ base: 12, lg: 5 }}>
          <BayesExplainer model={model} />
        </Grid.Col>
        <Grid.Col span={{ base: 12, lg: 7 }}>
          <BayesFormula model={model} />
        </Grid.Col>
        <Grid.Col span={12}>
          <CoefficientDensities
            intercept={model.intercept}
            coefficients={model.features.map((feature) => feature.coefficient)}
            sigma={model.sigma}
            mass={model.credible_mass}
          />
        </Grid.Col>
        <Grid.Col span={{ base: 12, lg: 5 }}>
          <ScenarioPanel
            model={model}
            inputs={inputs}
            onChange={(name, value) => setInputs((before) => ({ ...before, [name]: value }))}
            onReset={() => setInputs(defaultsOf(model))}
            forecast={current}
            updating={updating}
            failed={forecast.isError}
            bandText={
              current &&
              t("models.bayes.forecast.band", {
                mass,
                low: formatNumber(current.low, 0),
                high: formatNumber(current.high, 0),
                unit: model.unit,
              })
            }
            bandHint={t("models.bayes.forecast.hint", {
              draws: formatNumber(model.served_draws, 0),
            })}
          >
            {current && (
              <Text size="sm" c="var(--ce-text-secondary)" className={classes.numbers}>
                {t("models.bayes.forecast.credible", {
                  mass,
                  low: formatNumber(current.credible_low, 0),
                  high: formatNumber(current.credible_high, 0),
                  unit: model.unit,
                })}
              </Text>
            )}
          </ScenarioPanel>
        </Grid.Col>
        <Grid.Col span={{ base: 12, lg: 7 }}>
          <Panel h="100%">
            <Stack gap="sm">
              <Title order={3} size="h5">
                {t("models.chart.heading")}
              </Title>
              <ForecastChart
                history={model.history}
                granularity={model.granularity}
                unit={model.unit}
                alertBand={0}
                bandOf={predictiveBand}
                texts={{
                  label: t("models.bayes.chart.label", { unit: model.unit }),
                  validation: t("models.bayes.chart.validation"),
                  validationShort: t("models.bayes.chart.validationShort"),
                  band: t("models.bayes.chart.band"),
                }}
                scenario={
                  current
                    ? {
                        period: current.period,
                        prediction: current.prediction,
                        low: current.low,
                        high: current.high,
                      }
                    : null
                }
              />
            </Stack>
          </Panel>
        </Grid.Col>
        <Grid.Col span={{ base: 12, lg: 6 }}>
          <DiagnosticsPanel model={model} />
        </Grid.Col>
        <Grid.Col span={{ base: 12, lg: 6 }}>
          <PpcPanel ppc={model.ppc} unit={model.unit} granularity={model.granularity} />
        </Grid.Col>
        <Grid.Col span={12}>
          <ResidualsPanel residuals={model.residuals} metrics={model.metrics} unit={model.unit} />
        </Grid.Col>
        <Grid.Col span={12}>
          <ComparisonTable model={model} />
        </Grid.Col>
      </Grid>
    </Stack>
  );
}
