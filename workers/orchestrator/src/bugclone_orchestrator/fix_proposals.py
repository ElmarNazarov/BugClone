"""Review-only fix proposals (FP-17): ``fix_proposal.generate``.

The API queues the message when a user asks for a fix proposal on a completed run. The generator:

1. loads the run inputs (case, approved plan, source snapshot, project policy and budgets) and the
   latest finished analysis (its verified code references anchor the context);
2. builds a :class:`bugclone_llm.StructuredCaller` over the provider configured in the settings
   (``BUGCLONE_LLM_*``; the deterministic mock provider is the default) with the privacy egress scanner
   ``scanner_from_privacy(bugclone_privacy.scan_text, canaries=..., sensitive_values=...)`` fed with the
   canaries found in the case material and the sensitive-column values of an approved reference dataset;
3. asks ``bugclone_analysis.propose_fix`` for a diff, which validates it against the analysed files and
   runs ``git apply --check`` on throw-away copies;
4. derives the proposed full file contents by applying the checked diff to throw-away copies of the
   touched files (never to the snapshot or a repository) and reports everything through
   ``services.fix_proposals.record_result``.

The diff is never applied to the source; a pull request needs a separate ``CREATE_PULL_REQUEST``
approval in the API. A model never decides anything here beyond the text of a proposal: the verdict of
the run stays the oracle's.

External providers need the ``SEND_SANITIZED_TO_PROVIDER`` approval for the run (requested here, decided
by a human); until it is approved the proposal ends ``NEEDS_INPUT`` and names the approval.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import select

from bugclone_api.db.models import Analysis, Artifact, Case, FixProposal, Observation, Run
from bugclone_api.services import analysis as analysis_service
from bugclone_api.services import approvals
from bugclone_api.services import fix_proposals as fix_service
from bugclone_api.services.artifacts import to_ref
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import ApprovalStatus, ApprovalType, DataMode, ProviderLocality, RunStatus, Verdict
from bugclone_domain.errors import BugCloneError, NotFoundError, ValidationFailedError
from bugclone_domain.models.approvals import ApprovalScope
from bugclone_domain.models.dataset import Fixture
from bugclone_domain.models.evidence import AnalysisResult, CodeReference
from bugclone_domain.models.llm import BudgetLease
from bugclone_domain.models.oracle import TestPlan
from bugclone_domain.protocols import ModelProvider
from bugclone_orchestrator.datasets import load_manifest_reference
from bugclone_orchestrator.logs import get_logger
from bugclone_orchestrator.principal import ensure_service_principal
from bugclone_orchestrator.snapshots import materialize_source
from bugclone_orchestrator.workflow.inputs import RunInputs, load_inputs

log = get_logger("fix_proposals")
GENERATE_EVENT = fix_service.GENERATE_EVENT
REPRODUCED = (Verdict.VERIFIED_REPRODUCTION, Verdict.SYMPTOM_REPRODUCED)
MAX_FIX_CALLS = 3
GIT_TIMEOUT_S = 30
MAX_EVIDENCE_REFS = 200
MIN_SENSITIVE_CHARS = 4

ProviderFactory = Callable[[Any], ModelProvider]


def provider_environment(settings: Any, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """``BUGCLONE_LLM_*`` view of the settings (settings win; extras such as the fixtures dir stay)."""
    env = dict(os.environ if environ is None else environ)
    env["BUGCLONE_LLM_PROVIDER"] = str(getattr(settings, "llm_provider", None) or "mock")
    for attr, name in (
        ("llm_model", "BUGCLONE_LLM_MODEL"),
        ("llm_base_url", "BUGCLONE_LLM_BASE_URL"),
        ("llm_api_key_ref", "BUGCLONE_LLM_API_KEY_REF"),
    ):
        value = getattr(settings, attr, None)
        if value:
            env[name] = str(value)
    return env


def settings_provider(settings: Any) -> ModelProvider:
    """The provider configured in the settings (default: the deterministic mock provider, no egress)."""
    from bugclone_llm import config_from_env, get_provider

    env = provider_environment(settings)
    return get_provider(config_from_env(env), environ=env)


@dataclass(frozen=True)
class ProposalJob:
    proposal_id: str
    project_id: str
    case_id: str
    run_id: str
    max_context_files: int
    run_status: RunStatus
    run_verdict: Verdict | None


def find_canaries(texts: Iterable[str]) -> list[str]:
    """Seeded ``bcx_canary_*`` values present in the case material (always scanned for anyway)."""
    from bugclone_privacy.canary import CANARY_PATTERN

    found: set[str] = set()
    for text in texts:
        found.update(CANARY_PATTERN.findall(text or ""))
    return sorted(found)


def fixture_sensitive_values(fixture: Fixture, columns: Iterable[str]) -> list[str]:
    """Distinct string values (>= 4 chars) of the ``table.column`` entries in ``columns``."""
    wanted: dict[str, set[str]] = {}
    for item in columns:
        table, _, column = str(item).rpartition(".")
        if table:
            wanted.setdefault(table, set()).add(column)
            wanted.setdefault(table.rpartition(".")[2], set()).add(column)
    values: set[str] = set()
    for table, rows in fixture.tables.items():
        cols = wanted.get(table) or wanted.get(table.rpartition(".")[2])
        if not cols:
            continue
        for row in rows:
            for col in cols:
                value = row.get(col)
                if isinstance(value, str) and len(value) >= MIN_SENSITIVE_CHARS:
                    values.add(value)
    return sorted(values)


def _confined(root: Path, rel: str) -> Path | None:
    pure = PurePosixPath(rel)
    if pure.is_absolute() or any(part in ("", ".", "..") for part in pure.parts):
        return None
    base = root.resolve()
    target = (base / Path(*pure.parts)).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        return None
    return target if target.is_file() else None


def proposed_file_contents(source_dir: Path, diff: str, files: list[str]) -> tuple[dict[str, str] | None, str]:
    """Apply the checked ``diff`` to throw-away copies of ``files``; ``(contents, problem)``.

    ``git apply`` runs with an argv list inside a temporary repository; ``source_dir`` is only read."""
    git = shutil.which("git")
    if git is None:
        return None, "git is not installed on this host; the proposed file contents were not derived"
    with tempfile.TemporaryDirectory(prefix="bcfix-") as tmp:
        work = Path(tmp)
        try:
            subprocess.run([git, "init", "-q", str(work)], check=True, capture_output=True, timeout=GIT_TIMEOUT_S)
            for rel in files:
                source = _confined(source_dir, rel)
                if source is None:
                    return None, "a touched file is not part of the source snapshot"
                target = work / Path(*PurePosixPath(rel).parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
            patch = work / ".bugclone-proposal.patch"
            patch.write_bytes(diff.encode("utf-8"))
            done = subprocess.run(
                [
                    git,
                    "-c",
                    "core.autocrlf=false",
                    "-c",
                    "core.safecrlf=false",
                    "apply",
                    "--whitespace=nowarn",
                    patch.name,
                ],
                cwd=work,
                capture_output=True,
                timeout=GIT_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            return None, "git apply timed out while deriving the proposed file contents"
        except (OSError, subprocess.CalledProcessError):
            return None, "git could not prepare the throw-away copy"
        if done.returncode != 0:
            return None, "the diff did not apply to the throw-away copy"
        out: dict[str, str] = {}
        for rel in files:
            try:
                out[rel] = (work / Path(*PurePosixPath(rel).parts)).read_bytes().decode("utf-8")
            except (OSError, UnicodeDecodeError):
                return None, "a patched file is not UTF-8 text"
        return out, ""


def provider_scope(*, project_id: str, case_id: str, run_id: str, provider: str, destination: str) -> ApprovalScope:
    """SEND_SANITIZED_TO_PROVIDER for the fix-proposal context of one run to one provider destination."""
    return ApprovalScope(
        approval_type=ApprovalType.SEND_SANITIZED_TO_PROVIDER,
        project_id=project_id,
        case_id=case_id,
        run_id=run_id,
        spec_hash=content_hash({"purpose": "fix_proposal", "run_id": run_id, "provider": provider}),
        action="send_fix_context_to_provider",
        materials=[run_id],
        destinations=[destination],
        expected_effect=(
            "sanitized case text and the analysed source excerpts are sent to the provider to draft a "
            "review-only diff; nothing is applied"
        ),
    )


class FixProposalGenerator:
    """Outbox handler for ``fix_proposal.generate`` (registered by :class:`BuiltinHandlers`)."""

    def __init__(self, ctx: Any, *, provider_factory: ProviderFactory | None = None) -> None:
        self.ctx = ctx
        self.provider_factory: ProviderFactory = provider_factory or settings_provider

    def mapping(self) -> dict[str, Any]:
        return {GENERATE_EVENT: self.generate}

    async def generate(self, payload: dict[str, Any]) -> None:
        proposal_id = str(payload.get("fix_proposal_id") or "")
        if not proposal_id:
            raise ValidationFailedError("fix_proposal.generate needs fix_proposal_id")

        async def job() -> dict[str, Any]:
            return await self._generate(proposal_id)

        try:
            await self.ctx.activity(
                None, f"fix_proposal.generate:{proposal_id}", job, scope=f"fix_proposal:{proposal_id}"
            )
        except BugCloneError as exc:
            # A typed failure is the proposal's result; the message itself is done.
            log.info("fix proposal failed", extra={"fix_proposal_id": proposal_id, "error": exc.code})
            result = fix_service.FixProposalResult(status="FAILED", rationale=_failure_text(exc))
            await self._record(proposal_id, result)

    # ------------------------------------------------------------------ steps
    async def _generate(self, proposal_id: str) -> dict[str, Any]:
        job = await self._job(proposal_id)
        if job is None:
            return {"status": "already_finished"}
        if job.run_status != RunStatus.COMPLETED:
            raise ValidationFailedError("fix proposals need a completed run", details={"status": job.run_status.value})
        if job.run_verdict not in REPRODUCED:
            verdict = job.run_verdict.value if job.run_verdict else "none"
            return await self._finish(
                job,
                fix_service.FixProposalResult(
                    status="NEEDS_INPUT",
                    rationale=(
                        f"The run's verdict is {verdict}: a fix proposal needs a reproduced failure "
                        "(VERIFIED_REPRODUCTION or SYMPTOM_REPRODUCED) to reason about."
                    ),
                    evidence_refs=[f"run:{job.run_id}"],
                ),
            )
        inputs = await load_inputs(self.ctx, job.run_id)
        if inputs.source is None or not inputs.source.snapshot_artifact_id:
            return await self._finish(
                job,
                fix_service.FixProposalResult(
                    status="NEEDS_INPUT",
                    rationale="Attach a source snapshot to the case so the proposal can reference real code.",
                    evidence_refs=[f"run:{job.run_id}"],
                ),
            )
        checkout = await materialize_source(self.ctx, inputs.source)
        plan = await self._plan(inputs)
        analysis, material = await self._analysis(job.case_id)
        canaries = find_canaries(material)
        sensitive = await self._sensitive_values(inputs, plan, checkout.app_dir)
        case = inputs.case_spec()
        budgets = case.budgets
        if budgets.max_llm_calls <= 0 or budgets.max_tokens <= 0:
            return await self._finish(
                job,
                fix_service.FixProposalResult(
                    status="NEEDS_INPUT",
                    rationale="The case budget allows no model calls; raise max_llm_calls to request a proposal.",
                    evidence_refs=[f"run:{job.run_id}"],
                ),
            )
        provider = self.provider_factory(self.ctx.settings)
        try:
            from bugclone_analysis import propose_fix
            from bugclone_llm import StructuredCaller, scanner_from_privacy
            from bugclone_privacy import scan_text

            caps = await provider.capabilities()
            approved_external = False
            if caps.locality == ProviderLocality.REMOTE:
                approved_external, approval_id = await self._provider_approval(job, caps.provider, caps.destination)
                if not approved_external:
                    return await self._finish(
                        job,
                        fix_service.FixProposalResult(
                            status="NEEDS_INPUT",
                            rationale=(
                                f"The configured provider {caps.provider!r} is external: sending the sanitized "
                                f"context needs the SEND_SANITIZED_TO_PROVIDER approval {approval_id}; approve it "
                                "and request the proposal again, or configure the mock or a local provider."
                            ),
                            evidence_refs=[f"run:{job.run_id}", f"approval:{approval_id}"],
                        ),
                    )
            caller = StructuredCaller(
                provider,
                policy=inputs.policy,
                case_allows_external=inputs.external_provider_allowed,
                approved_external=approved_external,
                scanner=scanner_from_privacy(scan_text, canaries=canaries, sensitive_values=sensitive),
            )
            lease = BudgetLease(
                lease_id=f"fix-{job.proposal_id}",
                calls_remaining=min(budgets.max_llm_calls, MAX_FIX_CALLS),
                tokens_remaining=budgets.max_tokens,
            )
            proposal = await propose_fix(
                case=case,
                source_dir=checkout.app_dir,
                caller=caller,
                budget=lease,
                analysis=analysis,
                plan=plan,
                commit=checkout.commit or (inputs.source.commit_sha if inputs.source else None),
                run_id=job.run_id,
                max_context_files=job.max_context_files,
            )
        finally:
            close = getattr(provider, "aclose", None)
            if close is not None:
                await close()
        result = await self._result(job, proposal, checkout.app_dir, checkout.subdir)
        return await self._finish(job, result, provider=proposal.provider, model=proposal.model)

    async def _job(self, proposal_id: str) -> ProposalJob | None:
        async with self.ctx.database.session() as session:
            row = await session.get(FixProposal, proposal_id, populate_existing=True)
            if row is None:
                raise NotFoundError("fix proposal not found")
            if row.status != fix_service.PENDING:
                return None
            run = await session.get(Run, row.run_id)
            if run is None or run.case_id != row.case_id:
                raise NotFoundError("the run of the fix proposal was not found")
            return ProposalJob(
                proposal_id=row.id,
                project_id=row.project_id,
                case_id=row.case_id,
                run_id=row.run_id,
                max_context_files=int((row.parameters or {}).get("max_context_files", 5)),
                run_status=run.status,
                run_verdict=run.verdict,
            )

    async def _plan(self, inputs: RunInputs) -> TestPlan | None:
        if not inputs.plan_record_id:
            return None
        async with self.ctx.database.session() as session:
            case = await session.get(Case, inputs.case_id)
            if case is None:
                raise NotFoundError("case not found")
            record = await analysis_service.get_plan(session, case, inputs.plan_record_id)
            return TestPlan.model_validate(record.plan)

    async def _analysis(self, case_id: str) -> tuple[AnalysisResult | None, list[str]]:
        """Latest finished analysis (code references + observations) and the case's text material."""
        async with self.ctx.database.session() as session:
            case = await session.get(Case, case_id)
            if case is None:
                raise NotFoundError("case not found")
            material = [case.title or "", case.description_sanitized or ""]
            material.extend(json.dumps(v, ensure_ascii=False) for v in (case.expected, case.observed) if v)
            rows = (
                (
                    await session.execute(
                        select(Analysis)
                        .where(Analysis.case_id == case_id, Analysis.status == analysis_service.DONE)
                        .order_by(Analysis.created_at.desc(), Analysis.id.desc())
                        .limit(1)
                    )
                )
                .scalars()
                .all()
            )
            observations = (
                (await session.execute(select(Observation).where(Observation.case_id == case_id).limit(500)))
                .scalars()
                .all()
            )
            material.extend(o.text_sanitized for o in observations)
            if not rows:
                return None, material
            refs: list[CodeReference] = []
            for raw in rows[0].code_refs or []:
                try:
                    refs.append(CodeReference.model_validate(raw))
                except ValueError:
                    continue
            return (
                AnalysisResult(
                    case_id=case_id,
                    observations=[analysis_service.observation_out(o) for o in observations],
                    code_refs=refs,
                ),
                material,
            )

    async def _sensitive_values(self, inputs: RunInputs, plan: TestPlan | None, app_dir: Path) -> list[str]:
        """Sensitive-column values of the approved real reference dataset the run used (never logged)."""
        artifact_id = inputs.reference_dataset_artifact_id
        if inputs.run.data_mode != DataMode.APPROVED_REFERENCE_REDUCTION or not artifact_id:
            return []
        columns: list[str] = list(plan.fixture_strategy.sensitive_columns) if plan else []
        manifest = await asyncio.to_thread(load_manifest_reference, app_dir)
        if manifest.schema is not None:
            for table in manifest.schema.tables:
                columns.extend(f"{table.name}.{c.name}" for c in table.columns if c.sensitive)
        if not columns:
            return []
        async with self.ctx.database.session() as session:
            row = await session.get(Artifact, artifact_id)
            if row is None or row.project_id != inputs.project_id:
                raise NotFoundError("reference dataset artifact not found")
            ref = to_ref(row)
        try:
            fixture = Fixture.model_validate_json(await self.ctx.artifacts.read_bytes(ref))
        except ValueError as exc:
            raise ValidationFailedError("the reference dataset is not a bugclone.fixture.v1 document") from exc
        return fixture_sensitive_values(fixture, columns)

    async def _provider_approval(self, job: ProposalJob, provider: str, destination: str) -> tuple[bool, str]:
        scope = provider_scope(
            project_id=job.project_id,
            case_id=job.case_id,
            run_id=job.run_id,
            provider=provider,
            destination=destination,
        )
        ttl = int(self.ctx.config.approval_ttl_s or self.ctx.settings.approval_ttl_seconds)
        async with self.ctx.database.transaction() as session:
            approval = await approvals.find_reusable(
                session, project_id=job.project_id, scope_hash=scope.scope_hash(), approval_type=scope.approval_type
            )
            if approval is not None and approvals.effective_status(approval) == ApprovalStatus.APPROVED:
                await approvals.validate_and_consume(
                    session, approval_id=approval.id, scope=scope, approval_type=scope.approval_type
                )
                return True, approval.id
            if approval is None:
                principal = await ensure_service_principal(session)
                approval = await approvals.request(
                    session,
                    scope=scope,
                    requested_by=principal,
                    ttl_seconds=ttl,
                    reason="send the sanitized fix-proposal context to the configured external provider",
                )
            return False, approval.id

    async def _result(
        self, job: ProposalJob, proposal: Any, source_dir: Path, subdir: str | None
    ) -> fix_service.FixProposalResult:
        refs = [f"run:{job.run_id}", *proposal.evidence_refs]
        refs.extend(f"code:{r.path}:{r.line}" for r in proposal.code_refs)
        notes = [w for w in proposal.warnings if w]
        if proposal.status == "PROPOSED" and proposal.diff:
            if proposal.diff_sha256:
                refs.append(f"diff-sha256:{proposal.diff_sha256}")
            contents, problem = await asyncio.to_thread(
                proposed_file_contents, source_dir, proposal.diff, list(proposal.files)
            )
            files: list[Any] = []
            if contents is None:
                notes.append(f"{problem}; a pull request cannot be prepared from this proposal")
            else:
                from bugclone_integrations import FileChange

                prefix = (subdir or "").strip("/")
                files = [
                    FileChange(path=f"{prefix}/{rel}" if prefix else rel, content=text)
                    for rel, text in contents.items()
                ]
            return fix_service.FixProposalResult(
                status="PROPOSED",
                diff=proposal.diff,
                files=files,
                rationale=_with_notes(proposal.rationale, notes),
                evidence_refs=_bounded(refs),
            )
        if proposal.status == "NEEDS_INPUT":
            return fix_service.FixProposalResult(
                status="NEEDS_INPUT",
                rationale=_with_notes(proposal.rationale or "No safe fix was found.", notes),
                evidence_refs=_bounded(refs),
            )
        # REJECTED by the validator or the apply check: no usable diff came out of the model.
        return fix_service.FixProposalResult(
            status="FAILED",
            rationale=_with_notes(proposal.rationale or "The model did not return a usable proposal.", notes),
            evidence_refs=_bounded(refs),
        )

    async def _finish(
        self,
        job: ProposalJob,
        result: fix_service.FixProposalResult,
        *,
        provider: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        await self._record(job.proposal_id, result)
        return {"status": result.status, "provider": provider, "model": model}

    async def _record(self, proposal_id: str, result: fix_service.FixProposalResult) -> None:
        async with self.ctx.database.transaction() as session:
            principal = await ensure_service_principal(session)
            await fix_service.record_result(
                session, ports=self.ctx.get_ports(), proposal_id=proposal_id, result=result, created_by=principal
            )


def _bounded(refs: list[str]) -> list[str]:
    return [str(r)[:300] for r in dict.fromkeys(refs)][:MAX_EVIDENCE_REFS]


def _with_notes(text: str, notes: list[str]) -> str:
    if not notes:
        return text
    return f"{text}\n\nNotes:\n" + "\n".join(f"- {n}" for n in notes)


def _failure_text(exc: BugCloneError) -> str:
    remediation = (exc.details or {}).get("remediation") if isinstance(exc.details, dict) else None
    text = f"Fix proposal failed ({exc.code}): {exc.message}"
    return f"{text} Remediation: {remediation}" if remediation else text
