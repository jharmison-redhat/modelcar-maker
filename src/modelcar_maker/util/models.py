"""Union of [models] file selections per resolved repo, computed config-wide."""

from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from typing import Any

from .config import MODEL_CONTROL_KEYS
from .config import resolve_model_entry
from .helpers import normalize


@dataclass(frozen=True)
class RepoUnion:
    """The union of [models] file selections across every entry referencing one repo.

    full=True means at least one entry selects the whole repo (files empty or absent), so the union is the
    entire repo listing. Otherwise files holds every explicitly selected path. Callers treat the union as a
    retention/download scope, never as an entry's own strict selection.
    """

    full: bool = False
    files: frozenset[str] = field(default_factory=frozenset)


def compute_repo_unions(models: Mapping[str, Any]) -> dict[str, RepoUnion]:
    """Compute the union of files selections per repo across all non-control entries of the [models] section.

    Entries are grouped by normalize(repo_id), the live model directory identity, so case-differing aliases of
    one repo share a union. Repos referenced only positionally (no config entry) are absent from the result.
    """
    unions: dict[str, RepoUnion] = {}
    for key in models.keys():
        if key.lower() in MODEL_CONTROL_KEYS:
            continue
        entry = resolve_model_entry(models, key)
        normalized = normalize(entry.repo_id)
        if not entry.files:
            unions[normalized] = RepoUnion(full=True)
            continue
        existing = unions.get(normalized, RepoUnion())
        if existing.full:
            continue
        unions[normalized] = RepoUnion(files=existing.files | frozenset(entry.files))
    return unions
