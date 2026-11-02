// The two pages of the models' section, under its heading: the least-squares
// models ("Aprendizaje automático") and their Bayesian counterparts
// ("Bayesianos"). Links, as the loading section's tabs are, so the back
// button and a new tab work; the current one is marked for screen readers
// too (aria-current). The chosen model (?modelo=) goes along, so switching
// tabs keeps the model in view.
import { useTranslation } from "react-i18next";
import { Link, useLocation } from "react-router";

import { paths } from "../paths";
import classes from "../styles/app.module.css";

export function ModelsTabs() {
  const { t } = useTranslation();
  const { pathname, search } = useLocation();
  const model = new URLSearchParams(search).get("modelo");
  const query = model ? `?${new URLSearchParams({ modelo: model })}` : "";
  const bayesian = pathname === paths.bayesianModels;
  return (
    <nav aria-label={t("models.tabs.label")} className={classes.subnav}>
      <Link
        to={`${paths.models}${query}`}
        className={classes.subnavLink}
        aria-current={bayesian ? undefined : "page"}
      >
        {t("models.tabs.ml")}
      </Link>
      <Link
        to={`${paths.bayesianModels}${query}`}
        className={classes.subnavLink}
        aria-current={bayesian ? "page" : undefined}
      >
        {t("models.tabs.bayesian")}
      </Link>
    </nav>
  );
}
