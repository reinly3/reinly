"""Policy and Role documents: safe YAML parsing and schema validation (6.2.1, 6.2.10).

* YAML is parsed with a safe loader that also refuses anchors and aliases, so a small
  document can't expand into a huge one ("billion laughs").
* Each document is validated against ``policy.schema.json`` (a copy of the design file,
  kept identical by a test), then schema defaults are filled in so stored content is
  explicit.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

SCHEMA_PATH = Path(__file__).with_name("policy.schema.json")
DEFAULT_PACK_PATH = Path(__file__).with_name("default-policy-pack.yaml")
MAX_SOURCE_BYTES = 1024 * 1024
MAX_DOCUMENTS = 500


class _NoAliasLoader(yaml.SafeLoader):
    """SafeLoader that rejects anchors/aliases (no exponential expansion)."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.events.AliasEvent):
            event = self.peek_event()  # type: ignore[no-untyped-call]
            raise yaml.composer.ComposerError(
                None, None, "YAML aliases are not allowed in policy documents", event.start_mark
            )
        return super().compose_node(parent, index)


@dataclass
class DocumentError:
    document: str
    message: str
    pointer: str = ""

    def as_dict(self) -> dict[str, str]:
        out = {"document": self.document, "message": self.message}
        if self.pointer:
            out["pointer"] = self.pointer
        return out


@dataclass
class ParsedDocument:
    content: dict[str, Any]
    source_yaml: str

    @property
    def kind(self) -> str:
        return str(self.content["kind"])

    @property
    def name(self) -> str:
        return str(self.content["metadata"]["name"])


@dataclass
class ParseResult:
    documents: list[ParsedDocument] = field(default_factory=list)
    errors: list[DocumentError] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


@lru_cache(maxsize=1)
def policy_schema() -> dict[str, Any]:
    schema: dict[str, Any] = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return schema


@lru_cache(maxsize=1)
def _validator() -> Draft202012Validator:
    return Draft202012Validator(policy_schema())


def _defs() -> dict[str, Any]:
    defs: dict[str, Any] = policy_schema()["$defs"]
    return defs


def _fill(target: dict[str, Any], schema: dict[str, Any]) -> None:
    for name, prop in schema.get("properties", {}).items():
        if name not in target and "default" in prop:
            target[name] = copy.deepcopy(prop["default"])


def with_defaults(content: dict[str, Any]) -> dict[str, Any]:
    """Explicit defaults: priority, enforcement and approval options."""
    doc = copy.deepcopy(content)
    if doc.get("kind") == "Policy":
        spec = doc["spec"]
        _fill(spec, _defs()["Policy"]["properties"]["spec"])
        for rule in spec["rules"]:
            if rule["effect"] == "require_approval":
                rule.setdefault("approval", {})
                _fill(rule["approval"], _defs()["Approval"])
    return doc


def _pointer(path: Any) -> str:
    parts = [str(p).replace("~", "~0").replace("/", "~1") for p in path]
    return "/" + "/".join(parts) if parts else ""


def validate_document(content: Any, label: str) -> list[DocumentError]:
    if not isinstance(content, dict):
        return [DocumentError(label, "a document must be a mapping")]
    errors = sorted(_validator().iter_errors(content), key=lambda e: list(e.absolute_path))
    found = [DocumentError(label, e.message, _pointer(e.absolute_path)) for e in errors[:20]]
    if found:
        # oneOf hides the useful message; re-check against the matching kind for clarity.
        kind = content.get("kind")
        if kind in ("Policy", "Role"):
            sub = Draft202012Validator({"$ref": f"#/$defs/{kind}", "$defs": _defs()})
            detailed = sorted(sub.iter_errors(content), key=lambda e: list(e.absolute_path))
            found = [
                DocumentError(label, e.message, _pointer(e.absolute_path)) for e in detailed[:20]
            ]
        return found
    if content.get("kind") == "Policy":
        ids = [r["id"] for r in content["spec"]["rules"]]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            return [DocumentError(label, f"duplicate rule ids: {', '.join(dupes)}", "/spec/rules")]
    return []


def parse_documents(source: str, *, single: bool = False) -> ParseResult:
    """Parse one or more ``---``-separated YAML documents and validate each."""
    result = ParseResult()
    if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
        result.errors.append(DocumentError("source", "source is larger than 1 MiB"))
        return result
    try:
        loaded = [d for d in yaml.load_all(source, Loader=_NoAliasLoader) if d is not None]
    except yaml.YAMLError as exc:
        result.errors.append(DocumentError("source", f"invalid YAML: {exc}"))
        return result
    if not loaded:
        result.errors.append(DocumentError("source", "no documents found"))
        return result
    if single and len(loaded) != 1:
        result.errors.append(DocumentError("source", "expected exactly one document"))
        return result
    if len(loaded) > MAX_DOCUMENTS:
        result.errors.append(DocumentError("source", f"at most {MAX_DOCUMENTS} documents"))
        return result
    seen: set[tuple[str, str]] = set()
    for index, content in enumerate(loaded):
        name = content.get("metadata", {}).get("name") if isinstance(content, dict) else None
        label = str(name or f"document {index + 1}")
        errors = validate_document(content, label)
        if errors:
            result.errors.extend(errors)
            continue
        key = (content["kind"], content["metadata"]["name"])
        if key in seen:
            result.errors.append(DocumentError(label, f"duplicate {key[0]} name {key[1]!r}"))
            continue
        seen.add(key)
        text = yaml.safe_dump(content, sort_keys=False) if not single else source
        result.documents.append(ParsedDocument(with_defaults(content), text))
    return result


def dump_documents(contents: list[dict[str, Any]]) -> str:
    return yaml.safe_dump_all(contents, sort_keys=False, explicit_start=True)


def default_pack() -> list[dict[str, Any]]:
    parsed = parse_documents(DEFAULT_PACK_PATH.read_text(encoding="utf-8"))
    if not parsed.ok:  # pragma: no cover - guarded by a unit test
        raise RuntimeError(f"default policy pack is invalid: {parsed.errors}")
    return [d.content for d in parsed.documents]
