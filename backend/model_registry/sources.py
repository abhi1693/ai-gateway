"""Parse operator-authored YAML. This module has no network client."""

from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Self

from config.settings import Environment, Strict
from providers import BUILTINS
from providers.profile import Profile
from pydantic import Field, ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError
from ruamel.yaml.events import AliasEvent

from .schema import Code, Facts, Offering, Profiles


class CatalogSettings(Environment):
    catalog_directory: Path = Path(__file__).resolve().parents[2] / "catalog"
    catalog_refresh_seconds: int = Field(default=300, ge=60, le=86400)


class Manifest(Strict):
    schema_version: int = Field(alias="schema")
    provider: Code
    reviewed: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    source: str
    defaults: dict[str, object] = Field(default_factory=dict)
    models: list[dict[str, object]] = Field(min_length=1, max_length=2000)


def read_yaml(path: Path) -> dict[str, object]:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 512 * 1024:
        raise ValueError(f"Invalid catalog file {path.name}")
    return parse_yaml(path.name, path.read_text(encoding="utf-8"))


# Files are read for each refresh. Cache only parsing of identical text.
@lru_cache(maxsize=32)
def parse_yaml(filename: str, raw: str) -> dict[str, object]:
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


def validate[T: Strict](record: type[T], payload: object, location: str) -> T:
    # Show the location and field errors in the CLI, never echo the YAML values.
    try:
        return record.model_validate(payload)
    except ValidationError as exc:
        raise ValueError(f"{location} — {exc}") from None


# Provider-specific prices, API protocols and limits never transfer.
INHERITED_FACTS = {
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


def _read_manifest(path: Path, profiles: dict[str, Profile]) -> Manifest:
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
    return doc


@dataclass
class _Entry:
    location: str
    name: str
    defines_model: bool
    fields: dict[str, object]
    facts: dict[str, object]
    omit: list[str]

    @classmethod
    def parse(cls, doc: Manifest, row: dict[str, object], location: str) -> Self:
        if ("model" in row) == ("extends" in row):
            raise ValueError(f"{location} requires exactly one of model and extends")
        spec = row.copy()
        defines_model = "model" in spec
        name = spec.pop("model" if defines_model else "extends")
        if not isinstance(name, str) or "/" not in name or name.endswith("/"):
            raise ValueError(f"Specify a creator/model or a reference in {location}")
        fields = {
            "provider": doc.provider,
            "upstream_id": spec.pop("upstream_id", name.split("/", 1)[1]),
            "channel": spec.pop("channel", "api"),
            "source": spec.pop("source", doc.source),
            "reviewed": doc.reviewed,
        }
        remove = spec.pop("omit", [])
        if not isinstance(remove, list) or not all(
            isinstance(k, str) and k in Facts.model_fields for k in remove
        ):
            raise ValueError(f"Unknown omitted field in {location}")
        return cls(location, name, defines_model, fields, doc.defaults | spec, remove)

    def resolve(self, definitions: dict[str, Facts]) -> Offering:
        if self.name not in definitions:
            raise ValueError(f"Unknown model reference in {self.location}")
        facts = definitions[self.name]
        if not self.defines_model:
            inherited = facts.model_dump(
                include=INHERITED_FACTS, exclude=set(self.omit)
            )
            facts = validate(Facts, inherited | self.facts, self.location)
        return validate(
            Offering,
            dict(
                self.fields,
                canonical_id=self.name,
                defines_model=self.defines_model,
                facts=facts,
            ),
            self.location,
        )


def _read_entries(
    files: list[Path], profiles: dict[str, Profile]
) -> tuple[list[_Entry], dict[str, Facts]]:
    definitions = {}
    entries = []
    for path in files:
        doc = _read_manifest(path, profiles)
        for index, row in enumerate(doc.models, start=1):
            entry = _Entry.parse(doc, row, f"{path.name} entry {index}")
            if entry.defines_model:
                if entry.name in definitions or entry.omit:
                    raise ValueError(
                        f"Conflicting model definition in {entry.location}"
                    )
                definitions[entry.name] = validate(Facts, entry.facts, entry.location)
            entries.append(entry)
            if len(entries) > 20000:
                raise ValueError("Too many provider offerings")
    return entries, definitions


def read_catalog(root: Path) -> tuple[dict[str, Profile], list[Offering]]:
    profiles = validate(
        Profiles, read_yaml(root / "providers.yaml"), "providers.yaml"
    ).providers
    if set(profiles) != {p.id for p in BUILTINS}:
        raise ValueError("Every built-in adapter needs a provider profile")
    files = sorted((root / "models").glob("*.yaml"))
    if not 1 <= len(files) <= 256:
        raise ValueError("Invalid number of model manifests")
    # Resolve only after all files are read so references can precede definitions.
    entries, definitions = _read_entries(files, profiles)
    offerings = {}
    for entry in entries:
        item = entry.resolve(definitions)
        if item.id in offerings:
            raise ValueError(f"Duplicate provider offering in {entry.location}")
        offerings[item.id] = item
    return profiles, sorted(offerings.values(), key=lambda item: item.id)
