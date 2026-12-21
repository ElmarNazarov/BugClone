# SPDX-License-Identifier: Apache-2.0
"""Model provider contract (§8.4)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from bugclone_domain.enums import DataClassification, ModelErrorClass, ProviderLocality
from bugclone_domain.models.common import StrictModel


class ModelCapabilities(StrictModel):
    provider: str
    model_id: str
    locality: ProviderLocality
    supports_vision: bool = False
    supports_structured_output: bool = False
    supports_tools: bool = False
    context_limit: int = 8192
    destination: str = Field(default="local", description="Shown to users: where the data would go")


class ModelMessage(StrictModel):
    role: Literal["system", "user", "assistant"]
    content: str


class ModelAttachment(StrictModel):
    artifact_id: str
    media_type: str
    classification: DataClassification
    bytes_b64: str | None = Field(default=None, description="Only sanitized, approved content")


class SanitizedModelRequest(StrictModel):
    case_id: str | None = None
    purpose: Literal[
        "planner",
        "investigator",
        "fixture_strategist",
        "reviewer",
        "discovery_planner",
        "observation_extractor",
        "fix_proposal",
    ]
    prompt_version: str
    messages: list[ModelMessage] = Field(min_length=1)
    attachments: list[ModelAttachment] = Field(default_factory=list)
    policy_ref: str = "default"
    classification: DataClassification = DataClassification.PROJECT_SANITIZED
    max_output_tokens: int = Field(default=2048, ge=1, le=200_000)
    temperature: float = Field(default=0.0, ge=0, le=2)


class ModelUsage(StrictModel):
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float | None = None
    cost_is_estimate: bool = True


class StructuredModelResult(StrictModel):
    ok: bool
    data: dict[str, Any] | None = None
    error_class: ModelErrorClass | None = None
    error_message: str | None = None
    provider: str
    model: str
    prompt_version: str
    prompt_hash: str
    usage: ModelUsage = Field(default_factory=ModelUsage)
    attempts: int = 1


class BudgetLease(StrictModel):
    lease_id: str
    calls_remaining: int = Field(ge=0)
    tokens_remaining: int = Field(ge=0)
    expires_at: datetime | None = None
