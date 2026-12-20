"""Parse operator-authored YAML. This module has no network client."""

from datetime import date
from functools import lru_cache
from pathlib import Path

from providers import BUILTINS
from pydantic import Field, ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError
from ruamel.yaml.events import AliasEvent
from settings import Environment, Strict

from .schema import Code, Facts, Offering, Profiles


class CatalogSettings(Environment):
    catalog_directory: Path = Path(__file__).resolve().parents[3] / "catalog"
    catalog_refresh_seconds: int = Field(default=300, ge=60, le=86400)


class Manifest(Strict):
    schema_version: int = Field(alias="schema")
    provider: Code
    reviewed: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    source: str
    defaults: dict = Field(default_factory=dict)
    models: list[dict] = Field(min_length=1, max_length=2000)


def read_yaml(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 512 * 1024:
        raise ValueError(f"Invalid catalog file {path.name}")
    return parse_yaml(path.name, path.read_text(encoding="utf-8"))


# Files are read for each refresh. Cache only parsing of identical text.
@lru_cache(maxsize=32)
def parse_yaml(filename, raw):
    parser = YAML(typ="safe", pure=True)
    try:
        if any(isinstance(event, AliasEvent) for event in parser.parse(raw)):
            raise ValueError(f"{filename} does not support YAML aliases")
        data = parser.load(raw)
    except YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        location = f" on line {mark.line + 1}" if mark else ""
        raise ValueError(f"Invalid YAML in {filename}{location}") from exc
    if (
        not isinstance(data, dict)
        or type(data.get("schema")) is not int
        or data["schema"] != 1
    ):
        raise ValueError(f"Unsupported catalog schema in {filename}")
    return data


def validate(record, payload, location):
    # Show the location and field errors in the CLI, never echo the YAML values.
    try:
        return record.model_validate(payload)
    except ValidationError as exc:
        raise ValueError(f"{location} — {exc}") from None


def read_catalog(root):
    profiles = validate(
        Profiles, read_yaml(root / "providers.yaml"), "providers.yaml"
    ).providers
    if set(profiles) != {p.id for p in BUILTINS}:
        raise ValueError("Every built-in adapter needs a provider profile")
    base = {}
    rows = []
    files = sorted((root / "models").glob("*.yaml"))
    if not 1 <= len(files) <= 256:
        raise ValueError("Invalid number of model manifests")
    for path in files:
        doc = validate(Manifest, read_yaml(path), path.name)
        if doc.provider not in profiles or profiles[doc.provider].kind == "local":
            raise ValueError(f"Unknown or private provider in {path.name}")
        try:
            reviewed = date.fromisoformat(doc.reviewed)
        except ValueError:
            raise ValueError(f"Invalid catalog review date in {path.name}") from None
        if reviewed > date.today():
            raise ValueError(f"Future catalog review date in {path.name}")
        if doc.defaults.keys() - Facts.model_fields.keys():
            raise ValueError(f"Unknown defaults in {path.name}")
        for index, row in enumerate(doc.models, start=1):
            location = f"{path.name} entry {index}"
            if ("model" in row) == ("extends" in row):
                raise ValueError(
                    f"{location} requires exactly one of model and extends"
                )
            spec = row.copy()
            model = spec.pop("model", None)
            reference = spec.pop("extends", None)
            if (
                bool(model) == bool(reference)
                or not isinstance(model or reference, str)
                or "/" not in (model or reference)
                or (model or reference).endswith("/")
            ):
                raise ValueError(
                    f"Specify a creator/model or a reference in {location}"
                )
            name = model or reference
            fields = {
                "defines_model": model is not None,
                "provider": doc.provider,
                "upstream_id": spec.pop("upstream_id", name.split("/", 1)[1]),
                "canonical_id": name,
                "channel": spec.pop("channel", "api"),
                "source": spec.pop("source", doc.source),
                "reviewed": doc.reviewed,
            }
            remove = spec.pop("omit", [])
            if not isinstance(remove, list) or not all(
                isinstance(k, str) and k in Facts.model_fields for k in remove
            ):
                raise ValueError(f"Unknown omitted field in {location}")
            if model:
                if model in base or remove:
                    raise ValueError(f"Conflicting model definition in {location}")
                base[model] = validate(Facts, doc.defaults | spec, location)
            rows.append((fields, doc.defaults, spec, remove, reference, location))
            if len(rows) > 20000:
                raise ValueError("Too many provider offerings")
    entries = {}
    for fields, defaults, spec, remove, reference, location in rows:
        if reference and reference not in base:
            raise ValueError(f"Unknown model reference in {location}")
        facts = base[fields["canonical_id"]]
        if reference:
            # Provider-specific prices, API protocols and limits never transfer.
            inherited = facts.model_dump(
                include={
                    "name",
                    "family",
                    "description",
                    "released",
                    "knowledge",
                    "open_weights",
                    "operation",
                    "inputs",
                    "outputs",
                    "dimensions",
                }
            )
            for key in remove:
                inherited.pop(key, None)
            facts = validate(Facts, inherited | defaults | spec, location)
        item = validate(Offering, dict(**fields, facts=facts), location)
        if item.id in entries:
            raise ValueError(f"Duplicate provider offering in {location}")
        entries[item.id] = item
    return profiles, sorted(entries.values(), key=lambda item: item.id)
