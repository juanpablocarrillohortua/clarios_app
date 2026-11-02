// A Bayesian model in plain words, before any number: what it predicts, what
// a prior, a likelihood and a posterior are here, and how a credible interval
// differs from a predictive one. The model's own facts (its prior, how many
// draws, the interval's mass) are written in; the rest is es.json.
import { Stack, Title } from "@mantine/core";
import { useTranslation } from "react-i18next";

import type { BayesModelDetail } from "../api/bayesianModels";
import { Panel } from "../components/Panel";
import { formatNumber } from "./format";
import classes from "./models.module.css";
import { modelPredicts } from "./texts";

export function BayesExplainer({ model }: { model: BayesModelDetail }) {
  const { t } = useTranslation();
  const mass = formatNumber(model.credible_mass * 100, 0);
  const rows: [string, string][] = [
    [t("models.bayes.explain.predictsLabel"), modelPredicts(t, model.key)],
    [
      t("models.bayes.explain.priorLabel"),
      t(
        model.prior_set.name === "diffuse"
          ? "models.bayes.explain.prior"
          : "models.bayes.explain.priorTight",
      ),
    ],
    [t("models.bayes.explain.likelihoodLabel"), t("models.bayes.explain.likelihood")],
    [
      t("models.bayes.explain.posteriorLabel"),
      t("models.bayes.explain.posterior", { draws: formatNumber(model.served_draws, 0) }),
    ],
    [t("models.bayes.explain.credibleLabel"), t("models.bayes.explain.credible", { mass })],
    [t("models.bayes.explain.predictiveLabel"), t("models.bayes.explain.predictive", { mass })],
  ];

  return (
    <Panel h="100%">
      <Stack gap="sm">
        <Title order={3} size="h5">
          {t("models.bayes.explain.heading")}
        </Title>
        <dl className={classes.glossary}>
          {rows.map(([term, meaning]) => (
            <div key={term}>
              <dt>{term}</dt>
              <dd>{meaning}</dd>
            </div>
          ))}
        </dl>
      </Stack>
    </Panel>
  );
}
