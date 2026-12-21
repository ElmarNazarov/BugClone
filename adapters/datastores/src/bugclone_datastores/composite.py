# SPDX-License-Identifier: Apache-2.0
"""Composite multi-store datasets behind a load barrier (FP-06, FT-04).

A composite dataset is one :class:`~bugclone_domain.models.platform.FixtureSet` with a plan per datastore,
described by a shared :class:`~bugclone_domain.models.platform.LogicalEntityMap` and synthetic provenance.
Restoring several stores is not atomic, so Master FP-06 allows it only while the application is stopped and
requires a consistency check before the application starts. :class:`LoadBarrier` enforces exactly that:

``idle -> closed -> released | failed``; ``released -> consumed`` once the application is started.

Stores plug in through the structural :class:`CompositeStore` protocol; PostgreSQL (asyncpg) and MongoDB
(pymongo) drivers ship here, and any other adapter (for example the Redis dependency adapter) can implement
the same five members. Reports carry store ids, locators, synthetic ids (bounded samples) and exception class
names, never stored values or exception messages.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any, Literal, Protocol, runtime_checkable

from bugclone_datastores.live import apply_mongo_fixture, apply_mongo_reset, execute_postgres_script
from bugclone_datastores.naming import quote_ident
from bugclone_datastores.sqlexpr import Dialect
from bugclone_domain.errors import PolicyDeniedError, ValidationFailedError
from bugclone_domain.models.platform import (
    LOGICAL_IDENTITY_RE,
    CompositeBarrierReport,
    ConsistencyCode,
    ConsistencyFinding,
    EntityBinding,
    FixtureSet,
    LogicalEntityMap,
    StoreLoadReceipt,
    StorePlan,
)

MAX_SAMPLES = 5
NULL_SAMPLE = "<null>"
_SQL_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")
_MONGO_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_\-]{0,119}")


@runtime_checkable
class CompositeStore(Protocol):
    """One datastore of a composite dataset, driven by the trusted datastore layer."""

    store_id: str
    engine: str

    async def reset(self) -> None:
        """Bring the dedicated sandbox store back to its approved empty schema."""

    async def load(self, plan: StorePlan, payload: str) -> None:
        """Load the store-specific fixture payload of ``plan``."""

    async def keys(self, binding: EntityBinding) -> list[str]:
        """Store-native ids found under ``binding`` (one per record, duplicates kept)."""

    async def field_values(self, locator: str, field: str) -> list[str | None]:
        """Values of ``field`` for every record under ``locator`` (``None`` for null or missing)."""


@runtime_checkable
class ApplicationControl(Protocol):
    """The application of the composite dataset as the barrier sees it."""

    async def is_running(self) -> bool: ...

    async def start(self) -> None: ...


class BarrierState(StrEnum):
    IDLE = "idle"
    CLOSED = "closed"
    RELEASED = "released"
    FAILED = "failed"
    CONSUMED = "consumed"


# ---------------------------------------------------------------------------- static validation
def _invalid(message: str, kind: str, **details: Any) -> ValidationFailedError:
    return ValidationFailedError(message, details={"kind": kind, **details})


def validate_composite(fixture_set: FixtureSet, entity_map: LogicalEntityMap) -> None:
    """Check a composite fixture set against its map before any store is touched.

    Raises :class:`ValidationFailedError` with ``details.kind`` naming the first violated rule.
    """
    provenance = fixture_set.provenance
    if provenance is None or provenance.source != "synthetic":
        raise _invalid("a composite fixture set needs synthetic provenance", "provenance")
    if fixture_set.logical_entity_map_ref not in (None, entity_map.map_id):
        raise _invalid("the fixture set names another logical entity map", "map_mismatch")
    plan_stores = [p.store_id for p in fixture_set.plans]
    if len(plan_stores) != len(set(plan_stores)) or set(plan_stores) != set(entity_map.stores):
        raise _invalid(
            "the fixture plans must cover exactly the stores of the logical entity map",
            "store_mismatch",
            plans=sorted(set(plan_stores)),
            stores=sorted(entity_map.stores),
        )
    seen: dict[tuple[str, str, str], str] = {}
    for identity, natives in sorted(fixture_set.identity_map.items()):
        if not LOGICAL_IDENTITY_RE.fullmatch(identity):
            raise _invalid("identity keys must be '<entity>:<logical_id>'", "identity_key")
        entity_name = identity.split(":", 1)[0]
        entity = entity_map.entity(entity_name)
        if entity is None:
            raise _invalid("identity of an entity the map does not declare", "unknown_entity", entity=entity_name)
        bound = {b.store_id for b in entity.bindings}
        missing = sorted(bound - set(natives))
        if missing:
            raise _invalid(
                "identity has no store-native id for a binding store",
                "missing_store_id",
                identity=identity,
                stores=missing,
            )
        extra = sorted(set(natives) - bound)
        if extra:
            raise _invalid("identity names a store the entity is not bound to", "unbound_store", identity=identity)
        for store_id, native in natives.items():
            owner = seen.setdefault((entity_name, store_id, native), identity)
            if owner != identity:
                raise _invalid(
                    "two identities share one store-native id",
                    "duplicate_identity",
                    identities=sorted([owner, identity]),
                    store=store_id,
                )


def _natives(fixture_set: FixtureSet, entity: str, store_id: str) -> set[str]:
    prefix = f"{entity}:"
    return {
        natives[store_id]
        for identity, natives in fixture_set.identity_map.items()
        if identity.startswith(prefix) and store_id in natives
    }


def _finding(
    code: ConsistencyCode,
    store_id: str,
    samples: Sequence[str] = (),
    *,
    count: int | None = None,
    entity: str | None = None,
    locator: str | None = None,
    field: str | None = None,
    error: BaseException | None = None,
) -> ConsistencyFinding:
    ordered = sorted(set(samples))
    return ConsistencyFinding(
        code=code,
        store_id=store_id,
        entity=entity,
        locator=locator,
        field=field,
        count=count if count is not None else max(len(samples), 1),
        sample_ids=ordered[:MAX_SAMPLES],
        error_type=type(error).__name__ if error is not None else None,
    )


# ---------------------------------------------------------------------------- consistency check
async def check_consistency(
    fixture_set: FixtureSet, entity_map: LogicalEntityMap, stores: Mapping[str, CompositeStore]
) -> tuple[list[ConsistencyFinding], dict[str, int]]:
    """Observe every store and compare it with the identity map and the cross-store references.

    Returns the findings (empty when consistent) and the number of records observed per store.
    """
    findings: list[ConsistencyFinding] = []
    counts = {store_id: 0 for store_id in entity_map.stores}
    for entity in entity_map.entities:
        for binding in entity.bindings:
            store = stores[binding.store_id]
            try:
                observed = await store.keys(binding)
            except Exception as exc:  # reported as a typed finding, never its message
                findings.append(
                    _finding("observe_failed", binding.store_id, entity=entity.name, locator=binding.locator, error=exc)
                )
                continue
            counts[binding.store_id] += len(observed)
            expected = _natives(fixture_set, entity.name, binding.store_id)
            present = set(observed)
            groups: list[tuple[ConsistencyCode, list[str]]] = [
                ("duplicate_identity", [key for key, n in Counter(observed).items() if n > 1]),
                ("missing_identity", sorted(expected - present)),
                ("unmapped_record", sorted(present - expected)),
            ]
            findings.extend(
                _finding(code, binding.store_id, ids, entity=entity.name, locator=binding.locator)
                for code, ids in groups
                if ids
            )
    for ref in entity_map.references:
        store = stores[ref.store_id]
        try:
            values = await store.field_values(ref.locator, ref.field)
        except Exception as exc:  # reported as a typed finding, never its message
            findings.append(_finding("observe_failed", ref.store_id, locator=ref.locator, field=ref.field, error=exc))
            continue
        targets = _natives(fixture_set, ref.target_entity, ref.target_store_id)
        dangling = [
            NULL_SAMPLE if value is None else value
            for value in values
            if (value is None and not ref.nullable) or (value is not None and value not in targets)
        ]
        if dangling:
            findings.append(
                _finding(
                    "dangling_reference",
                    ref.store_id,
                    dangling,
                    count=len(dangling),
                    locator=ref.locator,
                    field=ref.field,
                )
            )
    return findings, counts


def barrier_digest(
    fixture_set: FixtureSet, entity_map: LogicalEntityMap, store_order: Sequence[str], payloads: Mapping[str, str]
) -> str:
    """Digest of what the barrier restores: the fixture set, the map, the store order and payload hashes."""
    document = {
        "fixture_set": fixture_set.model_dump(mode="json"),
        "map": entity_map.model_dump(mode="json"),
        "stores": list(store_order),
        "payloads": {
            plan.payload_ref: hashlib.sha256(payloads[plan.payload_ref].encode("utf-8")).hexdigest()
            for plan in fixture_set.plans
        },
    }
    canonical = json.dumps(document, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------- the barrier
class LoadBarrier:
    """Restores every store of a composite dataset and gates the application start (FP-06, FT-04)."""

    def __init__(
        self,
        fixture_set: FixtureSet,
        entity_map: LogicalEntityMap,
        stores: Sequence[CompositeStore],
        payloads: Mapping[str, str],
    ) -> None:
        validate_composite(fixture_set, entity_map)
        by_id = {store.store_id: store for store in stores}
        if len(by_id) != len(stores) or set(by_id) != {p.store_id for p in fixture_set.plans}:
            raise _invalid("one store driver is needed per fixture plan", "store_mismatch")
        missing = sorted(p.payload_ref for p in fixture_set.plans if p.payload_ref not in payloads)
        if missing:
            raise _invalid("fixture payload not provided", "missing_payload", payload_refs=missing)
        self.fixture_set = fixture_set
        self.entity_map = entity_map
        self._stores = by_id
        self._order = [p.store_id for p in fixture_set.plans]
        self._payloads = dict(payloads)
        self._digest = barrier_digest(fixture_set, entity_map, self._order, self._payloads)
        self._state = BarrierState.IDLE
        self._generation = 0
        self._lock = asyncio.Lock()
        self.report: CompositeBarrierReport | None = None

    @property
    def state(self) -> BarrierState:
        return self._state

    def _report(
        self,
        state: Literal["released", "failed"],
        receipts: dict[str, StoreLoadReceipt],
        findings: list[ConsistencyFinding],
    ) -> None:
        self.report = CompositeBarrierReport(
            fixture_set_id=self.fixture_set.fixture_set_id,
            map_id=self.entity_map.map_id,
            generation=self._generation,
            state=state,
            barrier_digest=self._digest,
            stores=[receipts[s] for s in self._order],
            findings=findings,
        )
        self._state = BarrierState.RELEASED if state == "released" else BarrierState.FAILED

    async def restore(self, app: ApplicationControl) -> CompositeBarrierReport:
        """Reset and load every store behind the closed barrier, then check consistency.

        Refused with :class:`PolicyDeniedError` (``application_running``) while the application runs: the
        restore is not atomic, so it is only allowed on a stopped application (FP-06).
        """
        async with self._lock:
            if await app.is_running():
                raise PolicyDeniedError(
                    "a non-atomic multi-store restore requires the application to be stopped",
                    details={"reason": "application_running"},
                )
            self._state = BarrierState.CLOSED
            self._generation += 1
            receipts = {
                store_id: StoreLoadReceipt(store_id=store_id, engine=self._stores[store_id].engine)
                for store_id in self._order
            }
            for store_id in self._order:  # every store is reset before any store is loaded
                try:
                    await self._stores[store_id].reset()
                except Exception as exc:  # typed finding; the barrier stays closed
                    self._report("failed", receipts, [_finding("reset_failed", store_id, error=exc)])
                    return self._released_or_failed()
                receipts[store_id].reset = True
            for plan in self.fixture_set.plans:
                try:
                    await self._stores[plan.store_id].load(plan, self._payloads[plan.payload_ref])
                except Exception as exc:  # typed finding; the barrier stays closed
                    self._report("failed", receipts, [_finding("load_failed", plan.store_id, error=exc)])
                    return self._released_or_failed()
                receipts[plan.store_id].loaded = True
            if await app.is_running():
                self._report("failed", receipts, [_finding("application_started", self._order[0])])
                return self._released_or_failed()
            findings, counts = await check_consistency(self.fixture_set, self.entity_map, self._stores)
            for store_id, records in counts.items():
                receipts[store_id].records = records
            self._report("failed" if findings else "released", receipts, findings)
            return self._released_or_failed()

    def _released_or_failed(self) -> CompositeBarrierReport:
        assert self.report is not None
        return self.report

    async def start_application(self, app: ApplicationControl) -> None:
        """Start the application, only from a released barrier and once per restore."""
        async with self._lock:
            if self._state is not BarrierState.RELEASED:
                raise PolicyDeniedError(
                    "the application starts only after the fixture barrier is released",
                    details={"reason": "barrier_closed", "state": self._state.value},
                )
            if await app.is_running():
                self._state = BarrierState.FAILED
                raise PolicyDeniedError(
                    "the application was started outside the barrier", details={"reason": "application_running"}
                )
            self._state = BarrierState.CONSUMED
            await app.start()


# ---------------------------------------------------------------------------- shipped store drivers
def _sql_table(locator: str) -> str:
    parts = locator.split(".")
    if not 1 <= len(parts) <= 2 or not all(_SQL_NAME.fullmatch(p) for p in parts):
        raise ValidationFailedError("locator is not a plain [schema.]table name", details={"kind": "locator"})
    return ".".join(quote_ident(p, Dialect.POSTGRES) for p in parts)


def _sql_column(name: str) -> str:
    if not _SQL_NAME.fullmatch(name):
        raise ValidationFailedError("field is not a plain column name", details={"kind": "locator"})
    return quote_ident(name, Dialect.POSTGRES)


class PostgresCompositeStore:
    """PostgreSQL store of a composite dataset over a caller-owned asyncpg connection.

    ``reset_sql`` is :meth:`PostgresAdapter.reset_sql` output (without psql meta-commands); ``sql`` payloads are
    :meth:`PostgresAdapter.render_fixture` scripts. Observation queries contain quoted identifiers only.
    """

    engine = "postgresql"

    def __init__(self, store_id: str, conn: Any, *, reset_sql: str) -> None:
        self.store_id = store_id
        self._conn = conn
        self._reset_sql = reset_sql

    async def reset(self) -> None:
        await execute_postgres_script(self._conn, self._reset_sql)

    async def load(self, plan: StorePlan, payload: str) -> None:
        if plan.format != "sql":
            raise ValidationFailedError("PostgreSQL loads 'sql' payloads only", details={"kind": "format"})
        await execute_postgres_script(self._conn, payload)

    async def keys(self, binding: EntityBinding) -> list[str]:
        values = await self.field_values(binding.locator, binding.key_field)
        return [v for v in values if v is not None]

    async def field_values(self, locator: str, field: str) -> list[str | None]:
        query = f"SELECT {_sql_column(field)}::text FROM {_sql_table(locator)}"  # noqa: S608 - quoted identifiers
        return [row[0] for row in await self._conn.fetch(query)]


def _mongo_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)  # ObjectId -> 24 hex digits, numbers -> decimal text


class MongoCompositeStore:
    """MongoDB store of a composite dataset over a caller-owned pymongo database (run off the event loop).

    ``reset_document`` is :meth:`MongoAdapter.reset_document` output; ``json_documents`` payloads are the JSON of
    :meth:`MongoAdapter.render_fixture_plan`. Locators are plain collection names of that database.
    """

    engine = "mongodb"

    def __init__(self, store_id: str, db: Any, *, reset_document: Mapping[str, Any]) -> None:
        self.store_id = store_id
        self._db = db
        self._reset = dict(reset_document)

    @staticmethod
    def _collection(locator: str) -> str:
        if not _MONGO_NAME.fullmatch(locator):
            raise ValidationFailedError("locator is not a plain collection name", details={"kind": "locator"})
        return locator

    async def reset(self) -> None:
        await asyncio.to_thread(apply_mongo_reset, self._db, self._reset)

    async def load(self, plan: StorePlan, payload: str) -> None:
        if plan.format != "json_documents":
            raise ValidationFailedError("MongoDB loads 'json_documents' payloads only", details={"kind": "format"})
        try:
            document = json.loads(payload)
        except ValueError as exc:
            raise ValidationFailedError("payload is not JSON", details={"kind": "format"}) from exc
        await asyncio.to_thread(apply_mongo_fixture, self._db, document)

    async def keys(self, binding: EntityBinding) -> list[str]:
        values = await self.field_values(binding.locator, binding.key_field)
        return [v for v in values if v is not None]

    async def field_values(self, locator: str, field: str) -> list[str | None]:
        if field.startswith("$") or "\x00" in field:
            raise ValidationFailedError("field is not a plain document path", details={"kind": "locator"})
        collection = self._db[self._collection(locator)]

        def read() -> list[str | None]:
            out: list[str | None] = []
            for doc in collection.find({}, {field: 1}):
                value: Any = doc
                for part in field.split("."):
                    value = value.get(part) if isinstance(value, dict) else None
                out.append(_mongo_text(value))
            return out

        return await asyncio.to_thread(read)
