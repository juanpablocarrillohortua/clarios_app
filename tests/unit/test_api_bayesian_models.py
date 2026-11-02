"""``/bayesian-models``: the Bayesian baseline models through the API (ADR 0013).

The service reads an in-memory store holding the hand-made model of
``tests/fixtures/bayesian_models.py``, whose four draws give forecasts that
can be worked out by hand; two tests read the real file store in a temporary
folder, to see the SHA-256 check refuse an altered file with a 503. Who may
call is tested here and in ``test_api_auth.py``.
"""

from __future__ import annotations

import math
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from tests.fixtures.bayesian_models import InMemoryBayesianModelStore, orec_bayes_model

from energy.adapters.file_bayesian_models import POINTER, FileBayesianModelStore
from energy.domain.baseline_models import ModelKey
from energy.domain.bayesian_models import Diagnostics
from energy.ports.bayesian_models import BayesianFit
from energy.services.bayesian_model_service import BayesianModelService

# Nothing of `energy.api` is imported at the top of this module: importing it
# builds the app and freezes the settings before a test can set them.

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

pytestmark = pytest.mark.unit

FORECAST = "/bayesian-models/orec_mensual/forecast"


#: The four convergence checks, as the API names their flags.
CHECKS = ("r_hat", "ess_bulk", "ess_tail", "divergences")


@pytest.fixture
def bind(app: FastAPI) -> Iterator[Callable[[BayesianModelService], None]]:
    """Return a function that binds the routes to a service, undone after the test."""
    from energy.api.deps import get_bayesian_model_service  # noqa: PLC0415

    def _bind(service: BayesianModelService) -> None:
        app.dependency_overrides[get_bayesian_model_service] = lambda: service

    yield _bind
    app.dependency_overrides.pop(get_bayesian_model_service, None)


@pytest.fixture
def store(bind: Callable[[BayesianModelService], None]) -> InMemoryBayesianModelStore:
    """Bind the routes to a store holding OREC's monthly Bayesian model."""
    memory = InMemoryBayesianModelStore(orec_bayes_model())
    bind(BayesianModelService(memory))
    return memory


# =============================================================================
# Reading
# =============================================================================
def test_lists_the_models_in_force(
    client: TestClient, auth_headers: Any, store: InMemoryBayesianModelStore
) -> None:
    response = client.get("/bayesian-models", headers=auth_headers("viewer"))

    assert response.status_code == 200
    assert response.json() == [
        {
            "key": "orec_mensual",
            "area": "OREC",
            "granularity": "month",
            "target": "kwh",
            "unit": "kWh",
            "trained_at": "2026-10-29T12:00:00Z",
            "training_start": "2026-04-01",
            "training_end": "2026-06-01",
            "n_training": 3,
            "coverage": 1.0,
            "validation_wape": 4.89,
            "validation_mase": 0.48,
            "converged": True,
            "priors": "diffuse",
            "sampler": "nutpie",
        }
    ]


def test_one_model_in_full_carries_its_priors_and_posteriors(
    client: TestClient, auth_headers: Any, store: InMemoryBayesianModelStore
) -> None:
    payload = client.get("/bayesian-models/orec_mensual", headers=auth_headers("viewer")).json()

    assert payload["equation"] == (
        "kwh = 100,000 + 5.00 * eq + 6,000 * (dias - 30) + Normal(0, sigma)"
    )
    assert payload["credible_mass"] == 0.94
    assert payload["ml_band_mass"] == 0.9
    assert payload["prior_set"] == {
        "name": "diffuse",
        "intercept_sd": 10.0,
        "coefficient_sd": 10.0,
        "sigma_scale": 10.0,
        "sigma_family": "half_normal",
        "description": "intercept ~ Normal(0, 10), coefficient ~ Normal(0, 10), "
        "sigma ~ HalfNormal(10), on the standardised scale",
    }
    assert payload["sampling"] == {
        "sampler": "nutpie",
        "chains": 4,
        "tune": 1000,
        "draws": 1000,
        "seed": 20261029,
    }
    assert payload["scaling"]["feature_sds"] == {"eq": 10_000.0, "dias": 1.0}
    eq, days = payload["features"]
    assert (eq["name"], eq["entered"], eq["default"]) == ("eq", True, 70_000.0)
    assert days["default"] == 31.0  # July
    assert eq["coefficient"]["mean"] == 5.0
    assert eq["coefficient"]["ols"] == 5.0
    assert eq["coefficient"]["excludes_zero"] is True
    assert eq["coefficient"]["density"]["x"] == [4.8, 5.0, 5.2]
    assert eq["coefficient"]["prior_density"]["y"] == [0.01, 0.01, 0.01]
    assert payload["intercept"]["prior_density"] is None
    assert payload["sigma"]["ols"] == 980.0
    assert payload["served_draws"] == 4
    assert payload["next_period"] == "2026-07-01"


def test_one_model_in_full_carries_its_checks(
    client: TestClient, auth_headers: Any, store: InMemoryBayesianModelStore
) -> None:
    payload = client.get("/bayesian-models/orec_mensual", headers=auth_headers("viewer")).json()

    convergence = payload["convergence"]
    assert convergence["final"]["passed"] is True
    assert convergence["final"]["failures"] == []
    assert convergence["worst_fold"]["max_r_hat"] == 1.004
    assert convergence["thresholds"] == {"max_r_hat": 1.01, "min_ess": 400.0, "max_divergences": 0}
    assert payload["metrics"]["coverage_94"] == 0.875
    assert payload["metrics"]["point"]["validation_mae"] == 27_044.0
    comparison = payload["comparison"]
    assert comparison["least_squares"]["validation_mae"] == 27_085.0
    assert comparison["least_squares_coverage_90"] == 0.833
    assert [row["name"] for row in comparison["coefficients"]] == [
        "intercepto",
        "eq",
        "dias",
        "sigma",
    ]
    assert [stat["name"] for stat in payload["ppc"]["statistics"]] == ["mean", "sd", "min", "max"]
    assert payload["loo"]["pareto_k_threshold"] == 0.7
    assert payload["residuals"]["acf_lags"] == [1, 2]
    assert payload["residuals"]["ljung_box_p"] == 0.86
    sensitivity = payload["sensitivity"]
    assert sensitivity["priors"]["name"] == "tight"
    assert sensitivity["shift_limit"] == 0.1
    assert sensitivity["data_dominated"] is True
    assert payload["timings"]["total_seconds"] == pytest.approx(21.1)
    first, second, _ = payload["history"]
    assert first["predicted"] is None
    assert first["low_94"] is None
    assert second["predicted"] == 451_000.0
    assert (second["low_94"], second["high_94"]) == (410_000.0, 492_000.0)
    assert second["ml_predicted"] == 451_200.0


def test_every_check_carries_its_verdict(
    client: TestClient, auth_headers: Any, store: InMemoryBayesianModelStore
) -> None:
    payload = client.get("/bayesian-models/orec_mensual", headers=auth_headers("viewer")).json()

    final = payload["convergence"]["final"]
    assert [final[f"{check}_passed"] for check in CHECKS] == [True] * 4
    assert all(stat["passed"] and stat["side"] is None for stat in payload["ppc"]["statistics"])
    assert (payload["ppc"]["p_low"], payload["ppc"]["p_high"]) == (0.025, 0.975)
    assert payload["residuals"]["independent"] is True
    assert payload["residuals"]["ljung_box_alpha"] == 0.05
    check_94, check_90 = payload["metrics"]["coverage_checks"]
    assert (check_94["mass"], check_94["share"], check_94["passed"]) == (0.94, 0.875, True)
    assert (check_90["mass"], check_90["side"]) == (0.9, None)


def test_a_failed_check_says_which_and_which_way(
    client: TestClient, auth_headers: Any, store: InMemoryBayesianModelStore
) -> None:
    model = orec_bayes_model()
    statistics = model.ppc.statistics
    store.rows = [
        (
            replace(
                model,
                fold_diagnostics=Diagnostics(
                    max_r_hat=1.05, min_ess_bulk=4_000.0, min_ess_tail=120.0, divergences=3
                ),
                ppc=replace(
                    model.ppc,
                    statistics=(
                        statistics[0],
                        statistics[1],
                        replace(statistics[2], p_value=0.002),
                        replace(statistics[3], p_value=0.99),
                    ),
                ),
                residuals=replace(model.residuals, ljung_box_p=0.01),
                metrics=replace(
                    model.metrics,
                    point=replace(model.metrics.point, validation_periods=24),
                    coverage_94=0.5,
                ),
            ),
            True,
        )
    ]

    payload = client.get("/bayesian-models/orec_mensual", headers=auth_headers("viewer")).json()

    fold = payload["convergence"]["worst_fold"]
    assert [fold[f"{check}_passed"] for check in CHECKS] == [False, True, False, False]
    assert fold["passed"] is False
    sides = {stat["name"]: (stat["passed"], stat["side"]) for stat in payload["ppc"]["statistics"]}
    # p near 0: the real minimum is above what the model simulates; near 1, the maximum below.
    assert sides["min"] == (False, "above")
    assert sides["max"] == (False, "below")
    assert sides["mean"] == (True, None)
    assert payload["residuals"]["independent"] is False
    check_94 = payload["metrics"]["coverage_checks"][0]
    assert (check_94["passed"], check_94["side"], check_94["periods"]) == (False, "below", 24)
    assert check_94["low"] == pytest.approx(0.94 - 1.96 * math.sqrt(0.94 * 0.06 / 24))


# =============================================================================
# Forecasts
# =============================================================================
def test_a_forecast_is_computed_from_the_stored_draws(
    client: TestClient, auth_headers: Any, store: InMemoryBayesianModelStore
) -> None:
    response = client.post(
        FORECAST, json={"inputs": {"eq": 70_000, "dias": 31}}, headers=auth_headers("operator")
    )

    assert response.status_code == 200
    payload = response.json()
    # The lines of the four draws: 448,000, 464,000, 462,000 and 450,000; with
    # their noise: 447,000, 465,000, 462,500 and 449,500.
    assert payload["prediction"] == pytest.approx(456_000.0)
    assert payload["median"] == pytest.approx(456_000.0)
    assert payload["credible_low"] == pytest.approx(448_180.0)
    assert payload["credible_high"] == pytest.approx(463_820.0)
    assert payload["low"] == pytest.approx(447_225.0)
    assert payload["high"] == pytest.approx(464_775.0)
    assert payload["low_90"] == pytest.approx(447_375.0)
    assert payload["high_90"] == pytest.approx(464_625.0)
    assert payload["interval_mass"] == 0.94
    assert payload["draws"] == 4
    assert payload["period"] == "2026-07-01"
    assert payload["intercept"] == pytest.approx(100_000.0)
    assert payload["terms"] == [
        {
            "feature": "eq",
            "coefficient": 5.0,
            "value": 70_000.0,
            "reference": None,
            "contribution": 350_000.0,
        },
        {
            "feature": "dias",
            "coefficient": 6_000.0,
            "value": 31.0,
            "reference": 30.0,
            "contribution": 6_000.0,
        },
    ]
    assert payload["per_unit"] == pytest.approx(456_000.0 / 70_000.0)
    assert payload["outside_training"] == []


def test_the_terms_add_up_to_the_forecast_when_the_summary_means_differ(
    client: TestClient, auth_headers: Any, bind: Callable[[BayesianModelService], None]
) -> None:
    # The summary's means are over every draw, the served draws a thinned
    # subset: on real data the two differ by sampling noise.
    model = orec_bayes_model()
    eq, days = model.coefficients
    shifted = replace(model, coefficients=(replace(eq, mean=5.2), replace(days, mean=5_000.0)))
    bind(BayesianModelService(InMemoryBayesianModelStore(shifted)))

    payload = client.post(
        FORECAST, json={"inputs": {"eq": 70_000, "dias": 31}}, headers=auth_headers("viewer")
    ).json()

    terms = payload["terms"]
    assert [term["coefficient"] for term in terms] == pytest.approx([5.0, 6_000.0])
    assert payload["intercept"] + sum(term["contribution"] for term in terms) == pytest.approx(
        payload["prediction"]
    )


def test_the_same_values_always_give_the_same_forecast(
    client: TestClient, auth_headers: Any, store: InMemoryBayesianModelStore
) -> None:
    body = {"inputs": {"eq": 55_000, "dias": 28}}
    first = client.post(FORECAST, json=body, headers=auth_headers("viewer")).json()
    second = client.post(FORECAST, json=body, headers=auth_headers("viewer")).json()

    assert first == second


def test_an_extrapolation_is_answered_and_flagged(
    client: TestClient, auth_headers: Any, store: InMemoryBayesianModelStore
) -> None:
    response = client.post(
        FORECAST, json={"inputs": {"eq": 95_000, "dias": 30}}, headers=auth_headers("viewer")
    )

    assert response.status_code == 200
    assert response.json()["outside_training"] == ["eq"]


def test_an_invalid_value_is_a_422_in_the_envelope(
    client: TestClient, auth_headers: Any, store: InMemoryBayesianModelStore
) -> None:
    response = client.post(
        FORECAST, json={"inputs": {"eq": 70_000, "dias": 32}}, headers=auth_headers("viewer")
    )

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_forecast_input"


# =============================================================================
# Refusals
# =============================================================================
@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("/bayesian-models/ensamble_mensual", "unknown_model"),
        ("/bayesian-models/fa_mensual", "model_not_trained"),
    ],
)
def test_unknown_and_untrained_models_are_404(
    client: TestClient,
    auth_headers: Any,
    store: InMemoryBayesianModelStore,
    path: str,
    code: str,
) -> None:
    response = client.get(path, headers=auth_headers("viewer"))

    assert response.status_code == 404
    assert response.json()["code"] == code


@pytest.mark.parametrize("method", ["list", "detail", "forecast"])
def test_an_altered_posterior_is_a_503(
    client: TestClient, auth_headers: Any, store: InMemoryBayesianModelStore, method: str
) -> None:
    store.unavailable.add(ModelKey.OREC_MENSUAL)
    headers = auth_headers("viewer")

    if method == "list":
        response = client.get("/bayesian-models", headers=headers)
    elif method == "detail":
        response = client.get("/bayesian-models/orec_mensual", headers=headers)
    else:
        response = client.post(FORECAST, json={"inputs": {"eq": 1, "dias": 30}}, headers=headers)

    assert response.status_code == 503
    assert response.json()["code"] == "posterior_unavailable"


def test_a_person_without_a_role_is_refused(
    client: TestClient, auth_headers: Any, store: InMemoryBayesianModelStore
) -> None:
    response = client.get("/bayesian-models", headers=auth_headers())

    assert response.status_code == 403


# =============================================================================
# The file store behind the routes
# =============================================================================
def _stored(root: Path) -> FileBayesianModelStore:
    """A file store in ``root`` holding the fixture model, its NetCDF a stand-in."""
    files = FileBayesianModelStore(root)

    def write_audit(path: Path) -> None:
        path.write_bytes(b"CDF")

    files.replace([BayesianFit(model=orec_bayes_model(), write_audit=write_audit)])
    return files


def test_the_file_store_serves_what_it_stored(
    client: TestClient,
    auth_headers: Any,
    bind: Callable[[BayesianModelService], None],
    tmp_path: Path,
) -> None:
    files = _stored(tmp_path)
    stored = files.current(ModelKey.OREC_MENSUAL)
    bind(BayesianModelService(files))

    response = client.post(
        FORECAST, json={"inputs": {"eq": 70_000, "dias": 31}}, headers=auth_headers("viewer")
    )

    assert stored is not None
    assert stored.draws == orec_bayes_model().draws
    assert stored.history == orec_bayes_model().history
    assert response.status_code == 200
    assert response.json()["prediction"] == pytest.approx(456_000.0)


@pytest.mark.parametrize("suffix", [".json", ".nc"])
def test_a_file_that_no_longer_matches_its_pointer_is_a_503(
    client: TestClient,
    auth_headers: Any,
    bind: Callable[[BayesianModelService], None],
    tmp_path: Path,
    suffix: str,
) -> None:
    bind(BayesianModelService(_stored(tmp_path)))
    (altered,) = (
        path for path in (tmp_path / "orec_mensual").glob(f"*{suffix}") if path.name != POINTER
    )
    altered.write_bytes(altered.read_bytes() + b" ")

    response = client.get("/bayesian-models/orec_mensual", headers=auth_headers("viewer"))

    assert response.status_code == 503
    assert response.json()["code"] == "posterior_unavailable"
