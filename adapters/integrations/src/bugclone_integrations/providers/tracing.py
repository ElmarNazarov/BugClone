# SPDX-License-Identifier: Apache-2.0
"""Live trace fetchers for Jaeger (query API) and Grafana Tempo (HTTP API). Optional: trace files can
always be imported offline with :func:`bugclone_integrations.traces.import_trace_file`."""

from __future__ import annotations

import re
from typing import Any, ClassVar

from bugclone_domain.models.api import IntegrationTestOut
from bugclone_domain.models.evidence import Observation
from bugclone_integrations.errors import IntegrationError, IntegrationValidationError
from bugclone_integrations.providers.base import ProviderClient
from bugclone_integrations.secrets import Secret
from bugclone_integrations.settings import TraceBackendSettings
from bugclone_integrations.traces import TraceDocument, parse_jaeger_trace, parse_otlp_trace, trace_observations

_TRACE_ID_RE = re.compile(r"^(?:[0-9a-f]{16}|[0-9a-f]{32})$")


class _TraceBackendClient(ProviderClient):
    settings_model = TraceBackendSettings
    settings: TraceBackendSettings
    requires_secret: ClassVar[bool] = False
    trace_path: ClassVar[str] = "/api/traces/{trace_id}"
    health_path: ClassVar[str] = "/"

    @classmethod
    def _connection(cls, settings: Any, secret: Secret | None) -> tuple[str, dict[str, str]]:
        headers: dict[str, str] = {}
        if settings.auth_scheme == "bearer":
            if secret is None:
                raise IntegrationValidationError(
                    f"{cls.provider} bearer auth needs secret_ref", provider=cls.provider, operation="configure"
                )
            headers["Authorization"] = f"Bearer {secret.reveal()}"
        return settings.base_url, headers

    def _check_trace_id(self, trace_id: str) -> str:
        normalized = trace_id.strip().lower()
        if not _TRACE_ID_RE.match(normalized):
            raise IntegrationValidationError(
                "trace id must be 16 or 32 hex characters", provider=self.provider, operation="fetch_trace"
            )
        return normalized

    def _parse(self, data: Any) -> TraceDocument:
        raise NotImplementedError

    async def fetch_trace(self, trace_id: str) -> TraceDocument:
        trace_id = self._check_trace_id(trace_id)
        data = await self.http.json("GET", self.trace_path.format(trace_id=trace_id), operation="fetch_trace")
        return self._parse(data)

    async def import_trace(
        self, trace_id: str, *, case_id: str, artifact_id: str | None = None
    ) -> tuple[TraceDocument, list[Observation]]:
        doc = await self.fetch_trace(trace_id)
        return doc, trace_observations(doc, case_id=case_id, artifact_id=artifact_id)

    async def test_connection(self) -> IntegrationTestOut:
        try:
            await self.http.request("GET", self.health_path, operation="health")
        except IntegrationError as exc:
            return IntegrationTestOut(provider=self.provider, ok=False, detail=exc.message)
        return IntegrationTestOut(provider=self.provider, ok=True, detail=f"{self.provider} API reachable")


class JaegerClient(_TraceBackendClient):
    provider: ClassVar[str] = "jaeger"
    health_path: ClassVar[str] = "/api/services"

    def _parse(self, data: Any) -> TraceDocument:
        return parse_jaeger_trace(data, redactor=self.redactor, max_spans=self.settings.max_spans)


class TempoClient(_TraceBackendClient):
    provider: ClassVar[str] = "tempo"
    health_path: ClassVar[str] = "/ready"

    def _parse(self, data: Any) -> TraceDocument:
        return parse_otlp_trace(data, redactor=self.redactor, max_spans=self.settings.max_spans, fmt="tempo")


__all__ = ["JaegerClient", "TempoClient"]
