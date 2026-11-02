// The model as a statistician writes it, set as text: the likelihood (each
// period's kWh is normal around its mean, with spread σ), the mean as a line
// in the variables, the priors on the standardised scale, and the same line
// with the posterior means in the plant's units. Greek letters and
// subscripts are markup, so a screen reader reads them as text.
import { Stack, Text, Title } from "@mantine/core";
import { Fragment } from "react";
import { useTranslation } from "react-i18next";

import type { BayesModelDetail } from "../api/bayesianModels";
import { Panel } from "../components/Panel";
import { formatNumber } from "./format";
import classes from "./models.module.css";
import { featureLabel } from "./texts";

/** "EQ", or "(Días del mes − 30)" for a variable measured from a reference. */
function variable(label: string, reference: number | null): string {
  return reference === null ? label : `(${label} − ${formatNumber(reference, 0)})`;
}

export function BayesFormula({ model }: { model: BayesModelDetail }) {
  const { t } = useTranslation();
  const priors = model.prior_set;
  const family =
    priors.sigma_family === "half_normal"
      ? t("models.bayes.formula.halfNormal")
      : t("models.bayes.formula.halfCauchy");

  return (
    <Panel h="100%">
      <Stack gap="sm">
        <Title order={3} size="h5">
          {t("models.bayes.formula.heading")}
        </Title>
        <div className={classes.formula} data-testid="bayes-formula">
          <span className={classes.formulaLabel}>{t("models.bayes.formula.likelihood")}</span>
          <span>
            {model.unit}
            <sub>t</sub> ~ Normal(μ<sub>t</sub>, σ)
          </span>
          <span className={classes.formulaLabel}>{t("models.bayes.formula.mean")}</span>
          <span>
            μ<sub>t</sub> = α
            {model.features.map((feature) => (
              <Fragment key={feature.name}>
                {" + "}β<sub>{featureLabel(t, feature.name)}</sub> ·{" "}
                {variable(featureLabel(t, feature.name), feature.reference)}
              </Fragment>
            ))}
          </span>
          <span className={classes.formulaLabel}>{t("models.bayes.formula.priors")}</span>
          <span>
            α ~ Normal(0, {formatNumber(priors.intercept_sd, 0)}) · β ~ Normal(0,{" "}
            {formatNumber(priors.coefficient_sd, 0)}) · σ ~ {family}(
            {formatNumber(priors.sigma_scale, 0)})
          </span>
          <span className={classes.formulaLabel}>
            {t("models.bayes.formula.posterior", { unit: model.unit })}
          </span>
          <span data-testid="bayes-posterior-line">
            μ = {formatNumber(model.intercept.mean, 0)}
            {model.features.map(({ name, reference, coefficient }) => (
              <Fragment key={name}>
                {` ${coefficient.mean < 0 ? "−" : "+"} ${formatNumber(Math.abs(coefficient.mean))} × `}
                {variable(featureLabel(t, name), reference)}
              </Fragment>
            ))}
            {" · "}σ = {formatNumber(model.sigma.mean, 0)}
          </span>
        </div>
        <Text size="xs" c="var(--ce-text-muted)">
          {t("models.bayes.formula.note")}
        </Text>
      </Stack>
    </Panel>
  );
}
