"""Schema and dependency snapshot built from exported metadata (properties, workflows, reports, lists).

The snapshot is the contract every validator checks against. Its fingerprint covers property definitions
and dependencies, so a portal that changed after export is detected as drift before anything is applied.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .util import norm_key, sha256_obj


def schema_fingerprint(properties: list[dict]) -> str:
    return sha256_obj(sorted(properties, key=lambda p: p["name"]))


@dataclass
class Snapshot:
    raw: dict
    props: dict = field(default_factory=dict)
    deps_by_prop: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict) -> "Snapshot":
        s = cls(raw=raw)
        for p in raw["properties"]:
            s.props[p["name"]] = p
        for d in raw.get("dependencies", []):
            for ref in d.get("references", []):
                s.deps_by_prop.setdefault(ref["property"], []).append(
                    {"id": d["id"], "type": d["type"], "name": d["name"], "values": ref.get("values")})
        return s

    @property
    def exported_at(self) -> str:
        return self.raw.get("exported_at", "")

    @property
    def fingerprint(self) -> str:
        return schema_fingerprint(self.raw["properties"])

    @property
    def lifecycle_order(self) -> list[str]:
        return self.raw.get("lifecycle_order", [])

    def options(self, prop: str) -> list[dict]:
        return self.props.get(prop, {}).get("options", []) or []

    def option_values(self, prop: str) -> set[str]:
        return {o["value"] for o in self.options(prop)}

    def is_enum(self, prop: str) -> bool:
        return self.props.get(prop, {}).get("type") == "enumeration"

    def dependents(self, prop: str, value: str | None = None) -> list[dict]:
        """Workflows, reports and lists that reference a property (or one of its option values)."""
        out = []
        for d in self.deps_by_prop.get(prop, []):
            if value is None or d["values"] is None or value in d["values"]:
                out.append(d)
        return out

    def label_index(self) -> dict:
        """Normalised property name and label -> internal name."""
        idx = {}
        for name, p in self.props.items():
            idx.setdefault(norm_key(name), name)
            idx.setdefault(norm_key(p.get("label", "")), name)
        return idx
