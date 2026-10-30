"""Keeps the Bayesian baseline models on disk: the full posterior, and a summary for the API.

Layer: adapters

Responsibility:
    Implements :class:`~energy.ports.bayesian_models.BayesianModelStore` in a
    folder (``BAYES_MODELS_DIR``, ``models/bayes`` by default, ignored by git
    and mounted read-only into the api container). Each model has a folder of
    its own::

        <key>/<stamp>.nc       the full posterior (NetCDF), for audit and the notebook
        <key>/<stamp>.json     the summary the API serves, with 1,000 thinned draws
        <key>/current.json     which pair is in force, with the SHA-256 of each

    Training again writes a new pair and moves the pointer; nothing is
    overwritten or deleted, so earlier models stay as they were (corrections
    supersede, never overwrite). Every pair is written before any pointer
    moves, and a pointer is replaced atomically.

    Reading checks both files against the pointer's SHA-256 and refuses a
    model whose files are missing or altered, or whose variables are no
    longer those of its spec in the code
    (:class:`~energy.domain.exceptions.PosteriorUnavailableError`). A model
    read once is kept in memory until its files change.

    The API needs only the summary: this module imports no array library,
    so the api image needs nothing it does not already have.

Depends on:
    ``energy.domain``, ``energy.ports``, the standard library.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import threading
import types
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Union, get_args, get_origin, get_type_hints

from energy.domain.baseline_models import SPECS, ModelKey, ModelSpec
from energy.domain.bayesian_models import BayesianModel
from energy.domain.exceptions import PosteriorUnavailableError

if TYPE_CHECKING:
    from energy.ports.bayesian_models import BayesianFit

POINTER: Final = "current.json"
#: The summary's own format; a reader refuses another.
FORMAT_VERSION: Final = 1
_HASH_CHUNK: Final = 1 << 20
#: Names the domain's annotations use only under ``TYPE_CHECKING``.
_NAMES: Final = {"date": date, "datetime": datetime, "Mapping": Mapping, "Sequence": Sequence}

_cache: dict[tuple[str, int, int], BayesianModel] = {}
_hashes: dict[tuple[str, int, int], str] = {}
_lock = threading.Lock()


def _sha256(path: Path) -> str:
    """The file's SHA-256, kept while its size and modification time do not change."""
    status = path.stat()
    key = (str(path), status.st_size, status.st_mtime_ns)
    with _lock:
        if key in _hashes:
            return _hashes[key]
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_HASH_CHUNK):
            digest.update(chunk)
    with _lock:
        _hashes[key] = digest.hexdigest()
    return digest.hexdigest()


# ---------------------------------------------------------------------- codec


def encode(value: Any) -> Any:  # noqa: PLR0911 - one return per kind of value
    """A domain value as JSON: dataclasses by field, a spec by its key and variables."""
    if isinstance(value, ModelSpec):
        return {"key": value.key.value, "features": list(value.feature_names)}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: encode(getattr(value, field.name)) for field in dataclasses.fields(value)
        }
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): encode(item) for key, item in value.items()}
    if isinstance(value, tuple | list):
        return [encode(item) for item in value]
    return value


def _hints(cls: type) -> dict[str, Any]:
    return get_type_hints(cls, localns=_NAMES)


def decode(annotation: Any, value: Any) -> Any:  # noqa: PLR0911 - one return per kind of type
    """A JSON value as the domain type ``annotation`` says.

    Raises:
        PosteriorUnavailableError: if a stored spec is no longer the code's.
    """
    origin = get_origin(annotation)
    if annotation is Any:
        return value
    if origin in (Union, types.UnionType):
        options = [arg for arg in get_args(annotation) if arg is not type(None)]
        return None if value is None else decode(options[0], value)
    if annotation is ModelSpec:
        spec = SPECS[ModelKey(value["key"])]
        if list(spec.feature_names) != list(value["features"]):
            raise PosteriorUnavailableError(
                "The model's variables are no longer those of its spec: train it again",
                model_key=value["key"],
            )
        return spec
    if dataclasses.is_dataclass(annotation) and isinstance(annotation, type):
        hints = _hints(annotation)
        return annotation(
            **{
                field.name: decode(hints[field.name], value[field.name])
                for field in dataclasses.fields(annotation)
                if field.name in value
            }
        )
    if origin is tuple:
        item = get_args(annotation)[0]
        return tuple(decode(item, entry) for entry in value)
    if origin in (Mapping, dict):
        item = get_args(annotation)[1]
        return {key: decode(item, entry) for key, entry in value.items()}
    if annotation is datetime:
        return datetime.fromisoformat(value)
    if annotation is date:
        return date.fromisoformat(value)
    if isinstance(annotation, type) and issubclass(annotation, Enum):
        return annotation(value)
    if annotation is float:
        return float(value)
    return value


def to_json_bytes(model: BayesianModel) -> bytes:
    """The summary as compact JSON; a number that is not finite is refused."""
    payload = {"format_version": FORMAT_VERSION, "model": encode(model)}
    return json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("utf-8")


def from_json_bytes(data: bytes) -> BayesianModel:
    """The summary back as a model.

    Raises:
        PosteriorUnavailableError: if it is of another format, or its spec changed.
    """
    payload = json.loads(data)
    if payload.get("format_version") != FORMAT_VERSION:
        raise PosteriorUnavailableError(
            "The summary is of another format: train the model again",
            format_version=payload.get("format_version"),
        )
    model: BayesianModel = decode(BayesianModel, payload["model"])
    return model


# ---------------------------------------------------------------------- store


def _write_atomically(path: Path, data: bytes) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    temporary.replace(path)


class FileBayesianModelStore:
    """The Bayesian models in a folder: NetCDF and summary per training, one pointer per model."""

    def __init__(self, root: Path) -> None:
        """Build the store on a folder; it is created when a model is first stored."""
        self._root = Path(root)

    def replace(self, fits: Sequence[BayesianFit]) -> list[BayesianModel]:
        """Write every fit's NetCDF and summary, then move every pointer.

        Returns:
            The models, with the time they were stored and their audit file.
        """
        trained_at = datetime.now(UTC)
        stamp = trained_at.strftime("%Y%m%dT%H%M%S%fZ")
        pointers: list[tuple[Path, dict[str, Any]]] = []
        stored: list[BayesianModel] = []
        for fit in fits:
            folder = self._root / fit.model.spec.key.value
            folder.mkdir(parents=True, exist_ok=True)
            audit = folder / f"{stamp}.nc"
            partial = folder / f"{stamp}.nc.tmp"
            fit.write_audit(partial)
            partial.replace(audit)
            model = dataclasses.replace(
                fit.model, trained_at=trained_at, audit_file=audit.name, audit_sha256=_sha256(audit)
            )
            summary = folder / f"{stamp}.json"
            data = to_json_bytes(model)
            _write_atomically(summary, data)
            pointers.append(
                (
                    folder / POINTER,
                    {
                        "trained_at": trained_at.isoformat(),
                        "summary": summary.name,
                        "summary_sha256": hashlib.sha256(data).hexdigest(),
                        "audit": audit.name,
                        "audit_sha256": model.audit_sha256,
                    },
                )
            )
            stored.append(model)
        for path, pointer in pointers:
            _write_atomically(path, json.dumps(pointer, indent=2).encode("utf-8"))
        return stored

    def current(self, key: ModelKey) -> BayesianModel | None:
        """Return the model in force of that key, checked against its pointer.

        Raises:
            PosteriorUnavailableError: if its files are missing, unreadable or altered.
        """
        folder = self._root / key.value
        pointer_path = folder / POINTER
        if not pointer_path.is_file():
            return None
        try:
            pointer = json.loads(pointer_path.read_bytes())
            summary = folder / pointer["summary"]
            audit = folder / pointer["audit"]
            if _sha256(summary) != pointer["summary_sha256"]:
                raise PosteriorUnavailableError(
                    "The summary does not match its pointer", model_key=key.value
                )
            if _sha256(audit) != pointer["audit_sha256"]:
                raise PosteriorUnavailableError(
                    "The NetCDF file does not match its pointer", model_key=key.value
                )
            status = summary.stat()
            cache_key = (str(summary), status.st_size, status.st_mtime_ns)
            with _lock:
                cached = _cache.get(cache_key)
            if cached is not None:
                return cached
            model = from_json_bytes(summary.read_bytes())
        except PosteriorUnavailableError:
            raise
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise PosteriorUnavailableError(
                "The model's files cannot be read", model_key=key.value, reason=type(exc).__name__
            ) from exc
        with _lock:
            _cache[cache_key] = model
        return model

    def list_current(self) -> list[BayesianModel]:
        """Return the model in force of every key that was trained, in the order of the specs."""
        return [model for key in SPECS if (model := self.current(key)) is not None]


__all__ = ["FileBayesianModelStore", "decode", "encode", "from_json_bytes", "to_json_bytes"]
