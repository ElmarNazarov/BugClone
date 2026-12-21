# SPDX-License-Identifier: Apache-2.0
"""Redis store of a composite multi-store dataset (FP-06, FT-04).

Implements the structural ``bugclone_datastores.composite.CompositeStore`` protocol on top of
:class:`~bugclone_dependencies.redis_adapter.RedisAdapter`, so the load barrier gets the adapter's safety
model unchanged: the store is reset only as the dedicated, sentinel-claimed sandbox database, seeds are the
FP-13 allowlisted commands, and no value reaches an exception message.

Entities are bound by a key template (``key_field = "$key"``, locator such as ``shop:cart:{id}``): the
store-native id is the part of the key that ``{id}`` matches. Any other key field, and the field of a
cross-store reference, is a hash field of every key under the template.
"""

from __future__ import annotations

from bugclone_dependencies.redis_adapter import RedisAdapter, parse_commands_text
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.platform import REDIS_KEY_FIELD, EntityBinding, StorePlan, redis_key_glob, redis_key_id


def _template(locator: str) -> str:
    if locator.count("{id}") != 1:
        raise ValidationFailedError(
            "a Redis locator is a key template with exactly one '{id}' placeholder", details={"kind": "locator"}
        )
    return locator


class RedisCompositeStore:
    """The Redis store of a composite dataset over a caller-owned :class:`RedisAdapter`."""

    engine = "redis"

    def __init__(self, store_id: str, adapter: RedisAdapter, *, max_keys: int = 100_000) -> None:
        self.store_id = store_id
        self._redis = adapter
        self._max_keys = max_keys

    async def reset(self) -> None:
        await self._redis.prepare()  # claims an empty dedicated database; refuses a foreign or non-empty one
        await self._redis.reset()

    async def load(self, plan: StorePlan, payload: str) -> None:
        if plan.format != "redis_commands":
            raise ValidationFailedError("Redis loads 'redis_commands' payloads only", details={"kind": "format"})
        await self._redis.execute_commands(parse_commands_text(payload))

    async def _keys(self, locator: str) -> list[str]:
        return await self._redis.scan_keys(redis_key_glob(_template(locator)), max_keys=self._max_keys)

    async def keys(self, binding: EntityBinding) -> list[str]:
        if binding.key_field != REDIS_KEY_FIELD:
            values = await self.field_values(binding.locator, binding.key_field)
            return [v for v in values if v is not None]
        template = _template(binding.locator)
        ids = (redis_key_id(template, key) for key in await self._keys(template))
        return [i for i in ids if i is not None]

    async def field_values(self, locator: str, field: str) -> list[str | None]:
        if field == REDIS_KEY_FIELD:
            template = _template(locator)
            return [redis_key_id(template, key) for key in await self._keys(template)]
        return [await self._redis.hash_field(key, field) for key in await self._keys(locator)]


__all__ = ["RedisCompositeStore"]
