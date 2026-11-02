# 13. The energy baseline models get Bayesian counterparts, with intervals

- **Status:** Proposed. Built between 2026-10-29 and 2026-11-02; the owner's
  check in a signed-in browser is pending.
- **Date:** 2026-11-02
- **Deciders:** Platform team, with the owner
- **Amends:** [ADR 0012](0012-the-app-shows-the-energy-baseline-models.md)
  (the app shows the energy baseline models), and with it the exception it
  makes to [ADR 0007](0007-figures-reach-people-through-power-bi.md)

## Context

The three baseline models of ADR 0012 are straight lines fitted by least
squares. Each coefficient is one number. A forecast comes with a 90 % "alert
band" built from the validation errors: one width for every scenario, and
not out of sample, since it is sized from the very errors it is then judged
on.

The owner asked for forecasts with honest intervals:
- how sure the model is of each coefficient;
- where the real consumption of a period should fall, for the values a
  person enters.

A Bayesian linear regression gives both. It is the same line, with a
distribution for every parameter. Four constraints shaped the build:

- **The least-squares models stay as they are:** their page, their API, their
  table in Gold. The two must be comparable on equal terms.
- **No new migration and no schema change.**
- **No PyMC, ArviZ or xarray in the api image.** These libraries are heavy,
  and the image rebuild is already slow (CLAUDE.md, "Tooling").
- **Sampling runs on one process.** On Windows, PyMC's multi-process sampler
  starts each chain by re-importing the program, and it hung on this machine.

## Decision

1. **The same three models, redone as Bayesian regressions.**
   - **Unchanged:** the target, the variables, the training window and the
     one-step validation (the very `TimeSeriesSplit` folds, checked against
     the periods the least-squares model validated on).
   - **The model:**
     `kwh ~ Normal(intercept + sum(coefficient * variable), sigma)`.
2. **Diffuse priors, on the standardised scale.**
   - **The priors:** intercept ~ Normal(0, 10), each coefficient ~ Normal(0,
     10), sigma ~ HalfNormal(10).
   - **The scale:** the energy and every numeric variable are measured in
     standard deviations of the training window; a 0/1 variable is kept as
     it is. On that scale the priors are ten times wider than anything the
     data show, so they rule out nothing and the data decide. The scales come
     from the data (an "autoscaled" prior, as rstanarm does), and
     `PRIOR_SETS` in `domain/bayesian_models.py` says so.
   - **The sensitivity check:** every final fit is repeated with priors ten
     times narrower, Normal(0, 1). A model is *data-dominated* when no
     parameter's mean moves by 0.1 posterior standard deviations or more.
3. **NUTS, four chains, one process, a fixed seed.**
   - **The sampler:** nutpie by default. PyTensor finds no C compiler here,
     and nutpie compiles a model once and then swaps in each fold's data.
     PyMC's own sampler (`SAMPLER=pymc`) is the fallback, with `cores=1`.
   - **The draws:** 4 chains × 1,000 draws after 1,000 tuning steps; seed
     20261029.
4. **Convergence is measured, never forced.** A fit converged when:
   - R-hat is at most 1.01;
   - bulk and tail ESS are at least 400;
   - there are no divergent transitions.

   This holds for the final fit, every validation fold and the sensitivity
   fit. A model that fails is not stored (`ConvergenceError`), and nothing
   is tuned to make it pass.
5. **Every check has a verdict, with its threshold in the domain.**
   `domain/bayesian_models.py` holds each threshold and judges each check.
   The API sends the flag; the app shows ✓ or ✕, with a sentence for each ✕.
   - **Convergence:** each of the four checks, for the final fit and the worst
     fold.
   - **Posterior predictive check:** a statistic fails when its Bayesian p
     lies outside [0.025, 0.975]. It says on which side the real value sits.
   - **Residuals:** Ljung-Box over min(10, n/5) lags; p below 0.05 means
     autocorrelated.
   - **Coverage:** the 94 % and 90 % predictive intervals agree with their
     mass when the share of validation periods inside them lies within 1.96
     binomial standard errors of it. The check is two-sided: too narrow or
     too wide.
6. **Stored as files, not in Gold.**
   - **Where:** `make models-bayes-train` (`energy models bayes train`, on the
     host, with the `bayes` and `analytics` extras) writes
     `models/bayes/<key>/`:
     - `<stamp>.nc`, the audit copy: the whole posterior with its chains and
       sampler statistics, the prior, the pointwise log-likelihood, the
       posterior predictive draws, the validation and the sensitivity fit;
     - `<stamp>.json`, the summary the API serves, with 1,000 thinned draws
       and a fixed standard-normal number per draw for the period's noise;
     - `current.json`, naming both with their SHA-256.
   - **Why files:** no migration was allowed. The audit copies are 7 to 17 MB
     each, too much for a database row. A NetCDF file is what ArviZ reads.
   - **Git:** `models/bayes/` is gitignored and regenerated by training.
7. **Three read-only routes, behind `models:view`.**
   - **The routes:**
     - `GET /api/bayesian-models`, the models in force;
     - `GET /api/bayesian-models/{model_key}`, one in full: priors,
       equation, every posterior with its density and its prior's,
       diagnostics, the predictive check, LOO and WAIC, the residuals'
       autocorrelation, the sensitivity, coverage, history with the
       validation intervals, and the comparison with least squares;
     - `POST /api/bayesian-models/{model_key}/forecast`.
   - **The forecast** is arithmetic over the stored draws, in plain Python:
     one line per draw (credible interval), plus that draw's sigma times its
     fixed noise (predictive interval). The same values always give the same
     answer, and nothing is sampled.
   - **The files** are mounted read-only into the api container. The API
     checks both hashes before serving; a missing or altered file is a 503
     `posterior_unavailable`.
8. **A second tab in "Modelos".** The section has two tabs: "Aprendizaje
   automático" (the least-squares page, unchanged) and "Bayesianos"
   (`/models/bayesian`). The Bayesian tab draws:
   - a plain-language explanation and the formula;
   - each parameter's density with its 94 % interval, its prior and the
     least-squares value;
   - the scenario and its forecast, with both intervals;
   - the trend chart with each period's predictive interval;
   - the diagnostics, the predictive check, the residuals' ACF and coverage;
   - the comparison table.

   All of it is hand-drawn SVG. The app computes nothing and compares
   nothing with a threshold.

## Consequences

- **The Bayesian models agree with least squares, and add intervals.** On the
  models trained on 2026-10-30:

  | | OREC monthly | F&A monthly | F&A daily |
  |---|---|---|---|
  | kWh per EQ, posterior mean (least squares) | 4.79 (4.79) | 16.77 (16.78) | 15.21 (15.24) |
  | Validation WAPE, Bayesian (least squares) | 4.89 % (4.89 %) | 4.72 % (4.72 %) | 12.37 % (12.35 %) |
  | Coverage of the 94 % / 90 % intervals | 87.5 % / 79.2 % | 100 % / 100 % | 96.7 % / 96.7 % |
  | Coverage of the least-squares 90 % band | 83.3 % | 79.2 % | 90.0 % |
  | Ljung-Box p | 0.19 | 0.075 | 0.25 |
  | Largest shift under the tight priors | 0.056 sd | 0.039 sd | 0.022 sd |
  | Training time (compile, folds, final, sensitivity) | 21 s | 14 s | 31 s |

  Every fit converged (R-hat at most 1.002, ESS at least 2,189, no
  divergence), and every coverage is within its expected range.
- **The daily model does not reproduce its lowest days.** Its predictive
  check fails on the minimum (p = 0.002). The real minimum is about 300 kWh,
  while almost every simulated data set has a day below zero. A Normal
  likelihood knows neither that energy cannot be negative nor that there is
  a base load. The predictive interval's lower end is therefore too low on
  idle days and Sundays; the API clips it at zero. A likelihood that
  respects zero (lognormal, gamma) would be another model and another ADR.
- **Some effects cannot be signed.** The interval of an extra day in the
  month holds zero in both monthly models (P(β > 0) of 0.84 and 0.92). So
  does the interval of a day without production in the daily model (0.22).
  The page says so in words beside those coefficients.
- **A fresh clone has no Bayesian models.** The tab says how to train them.
  Retraining is a command, as for the least-squares models (ADR 0012). It
  needs the `bayes` extra on the host, which CI does not install: the trainer
  tests skip there, as the scikit-learn trainer's do.
- **The first request after a start takes about 14 s,** while the API hashes
  the NetCDF copies. After that a model is served from memory while its
  files keep their size and modification time; a file that changes is
  hashed again.
- **The audit copies are the record of a fit.**
  `notebooks/eda_modelos_bayesianos.ipynb` reads them for every plot:
  - traces, ranks and the chains' autocorrelation;
  - prior against posterior, the forest against least squares, pairs;
  - the predictive check;
  - residuals with ACF, PACF and Ljung-Box;
  - the validation bands with their coverage;
  - Pareto k;
  - the sensitivity overlay.

  The trace and rank plots are not in the app, because the summary keeps
  thinned draws without their chains.
- **Power BI does not see these models either.** As in ADR 0012, a
  `reporting` view of them can be added later.
