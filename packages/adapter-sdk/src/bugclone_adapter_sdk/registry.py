# SPDX-License-Identifier: Apache-2.0
"""Local adapter registry built on the ``bugclone.adapters`` entry-point group (FP-24).

A distribution exposes adapters like this::

    [project.entry-points."bugclone.adapters"]
    fastapi-postgres = "bugclone_adapters_apps.registry:create_fastapi_postgres"

The entry-point value is a zero-argument factory (or class) returning an object with an
``AdapterManifest`` ``manifest`` attribute (e.g. a :class:`bugclone_domain.protocols.AppAdapter`).

Discovery is safe by construction: the trust policy (:mod:`bugclone_adapter_sdk.trust`) is evaluated
on distribution metadata *before* the entry point is imported. Untrusted or unapproved plugins are
listed with their decision but never loaded. Loaded adapters whose manifest is invalid, does not
match the entry-point name or is incompatible with this BugClone version are not activated.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from importlib.metadata import EntryPoint, entry_points
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field

from bugclone_adapter_sdk.errors import AdapterLifecycleError, LifecycleErrorCode
from bugclone_adapter_sdk.protocol import check_compatibility
from bugclone_adapter_sdk.trust import TrustDecision, TrustPolicy, canonical_distribution_name, evaluate_distribution
from bugclone_domain.models.platform import AdapterKind, AdapterManifest, LifecycleError
from bugclone_domain.version import TOOL_VERSION

ENTRY_POINT_GROUP: Final = "bugclone.adapters"


class RegisteredAdapter(BaseModel):
    """Registry entry (also for adapters that were *not* activated, with the reason)."""

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    name: str
    entry_point: str | None = None
    distribution: str | None = None
    distribution_version: str | None = None
    manifest: AdapterManifest | None = None
    trust: TrustDecision
    active: bool = False
    problems: list[LifecycleError] = Field(default_factory=list)
    builtin: bool = False


class AdapterRegistry:
    """Discovers, vets and serves adapters. Not thread-safe; build one per process/request scope."""

    def __init__(
        self,
        *,
        trust_policy: TrustPolicy | None = None,
        install_approvals: Iterable[str] = (),
        tool_version: str = TOOL_VERSION,
        entry_point_source: Callable[[], Iterable[EntryPoint]] | None = None,
    ) -> None:
        self.policy = trust_policy or TrustPolicy()
        self.install_approvals = frozenset(canonical_distribution_name(a) for a in install_approvals)
        self.tool_version = tool_version
        self._entry_point_source = entry_point_source or (lambda: entry_points(group=ENTRY_POINT_GROUP))
        self._entries: dict[str, RegisteredAdapter] = {}
        self._instances: dict[str, Any] = {}
        self._discovered = False

    # ------------------------------------------------------------------------------ registration
    def register(self, adapter: Any, *, builtin: bool = True, distribution: str | None = None) -> RegisteredAdapter:
        """Register an in-process adapter object (first-party code or tests)."""
        manifest = getattr(adapter, "manifest", None)
        if not isinstance(manifest, AdapterManifest):
            raise AdapterLifecycleError("schema_mismatch", "adapter object has no AdapterManifest 'manifest'")
        trust = TrustDecision(
            distribution=distribution,
            verdict="trusted_builtin" if builtin else "approved_unpinned",
            allowed=True,
            trusted=builtin,
            reason="registered in-process by trusted code",
        )
        problems = check_compatibility(manifest, tool_version=self.tool_version)
        entry = RegisteredAdapter(
            name=manifest.name,
            distribution=distribution,
            manifest=manifest.model_copy(update={"trusted": builtin}),
            trust=trust,
            active=not problems,
            problems=problems,
            builtin=builtin,
        )
        self._entries[manifest.name] = entry
        if entry.active:
            self._instances[manifest.name] = adapter
        return entry

    # ------------------------------------------------------------------------------ discovery
    def discover(self) -> list[RegisteredAdapter]:
        """Scan the entry-point group once (idempotent). Never raises for a bad plugin."""
        if self._discovered:
            return self.entries()
        self._discovered = True
        for ep in sorted(self._entry_point_source(), key=lambda e: e.name):
            if ep.name in self._entries:
                existing = self._entries[ep.name]
                existing.problems.append(
                    LifecycleError(
                        code="schema_mismatch",
                        message=f"duplicate adapter name {ep.name!r} from entry point {ep.value!r} ignored",
                    )
                )
                continue
            self._entries[ep.name] = self._load_entry_point(ep)
        return self.entries()

    def _load_entry_point(self, ep: EntryPoint) -> RegisteredAdapter:
        dist = ep.dist
        if dist is None:
            decision = TrustDecision(
                distribution=None,
                verdict="rejected",
                allowed=False,
                trusted=False,
                reason="entry point without an owning distribution",
            )
        else:
            decision = evaluate_distribution(dist, self.policy, install_approvals=self.install_approvals)
        entry = RegisteredAdapter(
            name=ep.name,
            entry_point=ep.value,
            distribution=decision.distribution,
            distribution_version=decision.version,
            trust=decision,
            builtin=decision.verdict == "trusted_builtin",
        )
        if not decision.allowed:
            # Unknown / unapproved distributions are a permission problem; pin mismatches mean the
            # installed content is not what was vetted (corrupt or tampered artifact).
            code: LifecycleErrorCode = "permission_denied"
            if decision.verdict == "rejected" and "allowlist" not in decision.reason and decision.distribution:
                code = "corrupt_artifact"
            entry.problems.append(LifecycleError(code=code, message=decision.reason))
            return entry
        try:
            target = ep.load()
            adapter = target() if callable(target) and not hasattr(target, "manifest") else target
        except Exception as exc:  # a broken plugin must not break discovery
            entry.problems.append(
                LifecycleError(
                    code="corrupt_artifact",
                    message=f"entry point {ep.value!r} failed to load: {type(exc).__name__}",
                    remediation="reinstall or remove the adapter distribution",
                )
            )
            return entry
        manifest = getattr(adapter, "manifest", None)
        if not isinstance(manifest, AdapterManifest):
            entry.problems.append(
                LifecycleError(code="schema_mismatch", message="adapter object has no AdapterManifest 'manifest'")
            )
            return entry
        if manifest.name != ep.name:
            entry.problems.append(
                LifecycleError(
                    code="schema_mismatch",
                    message=f"manifest name {manifest.name!r} does not match entry point name {ep.name!r}",
                )
            )
            return entry
        entry.manifest = manifest.model_copy(update={"trusted": decision.trusted, "digest": decision.digest})
        entry.problems.extend(check_compatibility(manifest, tool_version=self.tool_version))
        entry.active = not entry.problems
        if entry.active:
            self._instances[ep.name] = adapter
        return entry

    # ------------------------------------------------------------------------------ queries
    def entries(self, *, kind: AdapterKind | None = None) -> list[RegisteredAdapter]:
        out = sorted(self._entries.values(), key=lambda e: e.name)
        if kind is not None:
            out = [e for e in out if e.manifest is not None and e.manifest.kind == kind]
        return out

    def manifests(self, *, kind: AdapterKind | None = None, active_only: bool = True) -> list[AdapterManifest]:
        return [e.manifest for e in self.entries(kind=kind) if e.manifest is not None and (e.active or not active_only)]

    def get(self, name: str, *, kind: AdapterKind | None = None) -> Any:
        """Return an active adapter or raise a typed lifecycle error explaining why not."""
        if not self._discovered:
            self.discover()
        entry = self._entries.get(name)
        if entry is None:
            raise AdapterLifecycleError(
                "unsupported",
                f"no adapter named {name!r} is registered",
                remediation="run 'bugclone adapters list' to see installed adapters",
            )
        if not entry.active:
            problem = entry.problems[0] if entry.problems else LifecycleError(code="unsupported", message="inactive")
            raise AdapterLifecycleError.from_error(problem, adapter=name)
        if kind is not None and entry.manifest is not None and entry.manifest.kind != kind:
            raise AdapterLifecycleError("unsupported", f"adapter {name!r} is a {entry.manifest.kind} adapter")
        return self._instances[name]
