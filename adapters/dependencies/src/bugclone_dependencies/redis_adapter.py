# SPDX-License-Identifier: Apache-2.0
"""Redis dependency adapter (FP-13, FT-04, FT-10): limited key/value/hash/list/set/zset/TTL profile.

Safety model: the adapter only seeds, observes and resets a *dedicated* Redis database. ``prepare``
claims an empty database by writing a sentinel key bound to the runtime id; ``reset`` and ``cleanup``
refuse to ``FLUSHDB`` unless that sentinel is present and matches. Keys must live under the fixture
namespace (synthetic keys only). Values never appear in logs or exception messages.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import Field, model_validator

from bugclone_domain.enums import SupportLevel
from bugclone_domain.errors import PolicyDeniedError, ValidationFailedError
from bugclone_domain.models.common import StrictModel
from bugclone_domain.models.platform import CapabilityReport, StorePlan

REDIS_FIXTURE_SCHEMA = "bugclone.redis-fixture.v1"
SENTINEL_KEY = "__bugclone__:sandbox"
RedisType = Literal["string", "hash", "list", "set", "zset"]
_MIN_VERSION = (6, 2)


class RedisKeySeed(StrictModel):
    key: str = Field(min_length=1, max_length=512)
    type: RedisType = "string"
    value: Any
    ttl_ms: int | None = Field(default=None, ge=1, le=30 * 24 * 3600 * 1000)

    @model_validator(mode="after")
    def _shape(self) -> RedisKeySeed:
        v = self.value
        ok = {
            "string": isinstance(v, str | int | float) and not isinstance(v, bool),
            "hash": isinstance(v, dict) and bool(v) and all(_scalar(x) for x in v.values()),
            "list": isinstance(v, list) and bool(v) and all(_scalar(x) for x in v),
            "set": isinstance(v, list) and bool(v) and all(_scalar(x) for x in v),
            "zset": isinstance(v, dict)
            and bool(v)
            and all(isinstance(s, int | float) and not isinstance(s, bool) for s in v.values()),
        }[self.type]
        if not ok:
            raise ValueError(
                f"value shape does not fit redis type {self.type!r} "
                "(string: scalar; hash: non-empty object of scalars; list/set: non-empty array of scalars; "
                "zset: non-empty object member->score)"
            )
        if self.key == SENTINEL_KEY:
            raise ValueError("the sandbox sentinel key is reserved")
        return self


class RedisFixture(StrictModel):
    schema_version: Literal["bugclone.redis-fixture.v1"] = REDIS_FIXTURE_SCHEMA
    namespace: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_\-\.]{0,63}:$", description="Key prefix, e.g. 'app:'")
    keys: list[RedisKeySeed] = Field(default_factory=list)

    @model_validator(mode="after")
    def _namespace(self) -> RedisFixture:
        outside = [k.key for k in self.keys if not k.key.startswith(self.namespace)]
        if outside:
            raise ValueError(f"{len(outside)} key(s) are outside the fixture namespace {self.namespace!r}")
        names = [k.key for k in self.keys]
        if len(names) != len(set(names)):
            raise ValueError("duplicate keys in redis fixture")
        return self


class RedisKeyObservation(StrictModel):
    key: str
    type: str
    value: Any | None = None
    ttl_ms: int = Field(description="-1: no expiry, -2: key missing")
    truncated: bool = False


def _scalar(v: Any) -> bool:
    return isinstance(v, str | int | float | bool)


def _s(v: Any) -> str:
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, float) and v.is_integer():
        return repr(v)
    return str(v)


def render_commands(fixture: RedisFixture) -> list[list[str]]:
    """Deterministic command list (sorted by key) that recreates the fixture in an empty database."""
    cmds: list[list[str]] = []
    for seed in sorted(fixture.keys, key=lambda k: k.key):
        if seed.type == "string":
            cmd = ["SET", seed.key, _s(seed.value)]
            if seed.ttl_ms:
                cmd += ["PX", str(seed.ttl_ms)]
            cmds.append(cmd)
            continue
        if seed.type == "hash":
            flat = [x for field, val in sorted(seed.value.items()) for x in (str(field), _s(val))]
            cmds.append(["HSET", seed.key, *flat])
        elif seed.type == "list":
            cmds.append(["RPUSH", seed.key, *[_s(x) for x in seed.value]])
        elif seed.type == "set":
            cmds.append(["SADD", seed.key, *sorted({_s(x) for x in seed.value})])
        else:
            flat = [x for member, score in sorted(seed.value.items()) for x in (_s(score), str(member))]
            cmds.append(["ZADD", seed.key, *flat])
        if seed.ttl_ms:
            cmds.append(["PEXPIRE", seed.key, str(seed.ttl_ms)])
    return cmds


def render_commands_text(fixture: RedisFixture) -> str:
    """``redis_commands`` store-plan payload: one JSON argv array per line."""
    return "".join(json.dumps(c, ensure_ascii=False, separators=(",", ":")) + "\n" for c in render_commands(fixture))


def parse_commands_text(text: str) -> list[list[str]]:
    allowed = {"SET", "HSET", "RPUSH", "SADD", "ZADD", "PEXPIRE"}
    out: list[list[str]] = []
    for n, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            argv = json.loads(line)
        except ValueError as exc:
            raise ValidationFailedError(f"redis command line {n} is not JSON") from exc
        if not (isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv)):
            raise ValidationFailedError(f"redis command line {n} must be a JSON array of strings")
        if argv[0].upper() not in allowed:
            raise PolicyDeniedError(f"redis command line {n}: command is not in the seed allowlist")
        out.append(argv)
    return out


def store_plan(fixture: RedisFixture, *, store_id: str, payload_ref: str) -> StorePlan:
    return StorePlan(store_id=store_id, engine="redis", payload_ref=payload_ref, format="redis_commands")


def _decode(v: Any) -> Any:
    if isinstance(v, bytes):
        return v.decode("utf-8", errors="replace")
    return v


class RedisAdapter:
    """Seed / observe / reset one dedicated Redis database (redis-py asyncio client)."""

    def __init__(
        self,
        *,
        runtime_id: str,
        url: str | None = None,
        host: str = "127.0.0.1",
        port: int = 6379,
        db: int = 0,
        client: Any | None = None,
        socket_timeout_s: float = 5.0,
    ) -> None:
        if not runtime_id:
            raise ValueError("runtime_id is required (it binds the sandbox sentinel)")
        self.runtime_id = runtime_id
        if client is not None:
            self._client = client
        else:
            import redis.asyncio as aioredis

            if url:
                self._client = aioredis.Redis.from_url(url, socket_timeout=socket_timeout_s, decode_responses=False)
            else:
                self._client = aioredis.Redis(
                    host=host, port=port, db=db, socket_timeout=socket_timeout_s, decode_responses=False
                )

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> RedisAdapter:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    # ------------------------------------------------------------------ lifecycle
    async def preflight(self) -> list[CapabilityReport]:
        from redis.exceptions import RedisError

        try:
            await self._client.ping()
            info = await self._client.info("server")
        except (RedisError, OSError) as exc:
            return [
                CapabilityReport(
                    component="redis",
                    level=SupportLevel.BLOCKED,
                    detail=f"redis not reachable ({type(exc).__name__})",
                    remediation="start the dedicated sandbox redis service (pinned image redis:7.4-alpine)",
                )
            ]
        version = str(_decode(info.get("redis_version", "")))
        parts = tuple(int(p) for p in version.split(".")[:2] if p.isdigit())
        level = SupportLevel.SUPPORTED if parts >= _MIN_VERSION else SupportLevel.UNSUPPORTED
        return [
            CapabilityReport(
                component="redis",
                level=level,
                version=version,
                detail="key/value/hash/list/set/zset + TTL profile",
                remediation=None if level == SupportLevel.SUPPORTED else "use redis >= 6.2 (tested: 7.4)",
            )
        ]

    async def _sentinel(self) -> str | None:
        v = await self._client.get(SENTINEL_KEY)
        return None if v is None else str(_decode(v))

    async def prepare(self) -> None:
        """Claim the database. Refuses a non-empty database that is not already ours."""
        owner = await self._sentinel()
        if owner == self.runtime_id:
            return
        if owner is not None:
            raise PolicyDeniedError(
                "redis database is claimed by another sandbox runtime", details={"reason": "foreign_sentinel"}
            )
        size = int(await self._client.dbsize())
        if size:
            raise PolicyDeniedError(
                "refusing to use a non-empty redis database that is not a dedicated sandbox instance",
                details={"reason": "not_dedicated", "keys": size},
            )
        await self._client.set(SENTINEL_KEY, self.runtime_id)

    async def _require_claim(self) -> None:
        if await self._sentinel() != self.runtime_id:
            raise PolicyDeniedError(
                "redis database is not claimed by this runtime; call prepare() on a dedicated instance",
                details={"reason": "unclaimed"},
            )

    async def load(self, fixture: RedisFixture) -> dict[str, int]:
        await self._require_claim()
        return await self.execute_commands(render_commands(fixture))

    async def execute_commands(self, commands: list[list[str]]) -> dict[str, int]:
        await self._require_claim()
        allowed = {"SET", "HSET", "RPUSH", "SADD", "ZADD", "PEXPIRE"}
        for argv in commands:
            if argv[0].upper() not in allowed:
                raise PolicyDeniedError("redis command is not in the seed allowlist")
        async with self._client.pipeline(transaction=True) as pipe:
            for argv in commands:
                pipe.execute_command(*argv)
            await pipe.execute()
        return {"commands": len(commands), "keys": len({c[1] for c in commands})}

    async def observe_key(self, key: str, *, max_elements: int = 1000) -> RedisKeyObservation:
        c = self._client
        ktype = str(_decode(await c.type(key)))
        ttl = int(await c.pttl(key))
        truncated = False
        value: Any = None
        if ktype == "string":
            value = _decode(await c.get(key))
        elif ktype == "hash":
            raw = await c.hgetall(key)
            value = {str(_decode(k)): _decode(v) for k, v in sorted(raw.items())}
            truncated = len(value) > max_elements
            if truncated:
                value = dict(list(value.items())[:max_elements])
        elif ktype == "list":
            n = int(await c.llen(key))
            truncated = n > max_elements
            value = [_decode(v) for v in await c.lrange(key, 0, max_elements - 1)]
        elif ktype == "set":
            members = sorted(str(_decode(v)) for v in await c.smembers(key))
            truncated = len(members) > max_elements
            value = members[:max_elements]
        elif ktype == "zset":
            n = int(await c.zcard(key))
            truncated = n > max_elements
            value = {str(_decode(m)): s for m, s in await c.zrange(key, 0, max_elements - 1, withscores=True)}
        return RedisKeyObservation(key=key, type=ktype, value=value, ttl_ms=ttl, truncated=truncated)

    async def observe(self, pattern: str = "*", *, max_keys: int = 1000) -> list[RedisKeyObservation]:
        keys: list[str] = []
        async for raw in self._client.scan_iter(match=pattern, count=500):
            key = str(_decode(raw))
            if key == SENTINEL_KEY:
                continue
            keys.append(key)
            if len(keys) >= max_keys:
                break
        return [await self.observe_key(k) for k in sorted(keys)]

    async def scan_keys(self, pattern: str, *, max_keys: int = 100_000) -> list[str]:
        """Every key matching ``pattern`` except the sentinel; more than ``max_keys`` is refused, not cut."""
        keys: list[str] = []
        async for raw in self._client.scan_iter(match=pattern, count=500):
            key = str(_decode(raw))
            if key == SENTINEL_KEY:
                continue
            keys.append(key)
            if len(keys) > max_keys:
                raise ValidationFailedError("too many redis keys to observe", details={"max_keys": max_keys})
        return sorted(keys)

    async def hash_field(self, key: str, field: str) -> str | None:
        """One field of a hash key (``None`` when the key or the field is missing)."""
        value = await self._client.hget(key, field)
        return None if value is None else str(_decode(value))

    async def reset(self) -> None:
        """FLUSHDB the dedicated database and re-claim it (fresh state between attempts)."""
        await self._require_claim()
        await self._client.flushdb()
        await self._client.set(SENTINEL_KEY, self.runtime_id)

    async def cleanup(self) -> None:
        """Idempotent: wipe synthetic keys and the sentinel if (and only if) the database is ours."""
        owner = await self._sentinel()
        if owner is None:
            if int(await self._client.dbsize()) == 0:
                return
            raise PolicyDeniedError("redis database is not claimed by this runtime", details={"reason": "unclaimed"})
        if owner != self.runtime_id:
            raise PolicyDeniedError(
                "redis database is claimed by another runtime", details={"reason": "foreign_sentinel"}
            )
        await self._client.flushdb()
