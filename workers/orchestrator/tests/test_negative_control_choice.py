# SPDX-License-Identifier: Apache-2.0
"""Which negative control decides a discovery hand-off (Master §21.7 step 7, BD-17, DT-13, FR-25).

The sequence control (the recorded sequence without its violating step) refutes an action-caused failure.
When the failure is still there without the step, it is caused by the data (an API invariant probed on a
stored record): the sequence control cannot refute it, and the dataset control of the approved trigger
(the recipe "the same request on data without the trigger") decides. The gate stays strict: no control
dataset, or a control that does not pass, leaves the finding unverified.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bugclone_domain.enums import OracleOutcome, Verdict
from bugclone_domain.models.dataset import Fixture
from bugclone_domain.models.oracle import (
    AssertionResult,
    HttpAction,
    HttpRequestSpec,
    HttpStatusCheck,
    NegativeControl,
    OracleResult,
    OracleSpec,
    ReferenceFailure,
)
from bugclone_oracle import aggregate_verification
from bugclone_oracle.testing import make_result
from bugclone_orchestrator.evaluation import DATA_NEGATIVE_NOTE, SEQUENCE_NEGATIVE_NOTE, violation_without_trigger
from bugclone_orchestrator.workflow.reproduce import ReproduceWorkflow

CHECK = "invoice-total-ok"


def _probe_oracle() -> OracleSpec:
    """The hand-off oracle of an API invariant: one probe request in the actions phase."""
    return OracleSpec(
        oracle_id="inv-invoice-total-available-v1",
        requests={"invoice_total": HttpRequestSpec(method="GET", path="/invoices/2077/total")},
        actions=[HttpAction(request="invoice_total")],
        expected=[HttpStatusCheck(id=CHECK, request="invoice_total", equals=200)],
        reference_failure=ReferenceFailure(
            category="contract_violation", predicate="invariant invoice-total-available-v1 v1", failed_check_ids=[CHECK]
        ),
        negative_control=NegativeControl(fixture_ref="generated:negative", description="all discounts present"),
    )


def _control(outcome: OracleOutcome, failed: list[str], *, preconditions: bool = True) -> OracleResult:
    result = make_result(outcome, run_index=4, is_negative_control=True, preconditions_pass=preconditions)
    return result.model_copy(
        update={"assertions": [AssertionResult(id=c, phase="expected", passed=False) for c in failed]}
    )


def _workflow(sequence: OracleResult, dataset: OracleResult | None) -> tuple[ReproduceWorkflow, list[str]]:
    wf = ReproduceWorkflow(SimpleNamespace(), SimpleNamespace(run_id="run-1"))
    wf.lab_reference = SimpleNamespace()  # type: ignore[assignment]
    calls: list[str] = []

    async def sequence_negative(*_: Any, **__: Any) -> tuple[OracleResult, Fixture | None]:
        calls.append("sequence")
        return sequence, None

    async def dataset_negative(*_: Any, **__: Any) -> tuple[tuple[OracleResult, Fixture] | None, str | None]:
        calls.append("dataset")
        if dataset is None:
            return None, "no negative-control dataset satisfies the inverted trigger"
        return (dataset, Fixture(tables={})), None

    wf._sequence_negative = sequence_negative  # type: ignore[method-assign]
    wf._dataset_negative = dataset_negative  # type: ignore[method-assign]
    return wf, calls


def _pc() -> Any:
    return SimpleNamespace(
        oracle=SimpleNamespace(spec=_probe_oracle()),
        plan=SimpleNamespace(provenance=SimpleNamespace(planner="discovery")),
    )


async def _choose(wf: ReproduceWorkflow) -> OracleResult | None:
    data = SimpleNamespace(minimal=None, minimal_hash="app-state", signature=None)
    result, _ = await wf._negative_control(_pc(), data, SimpleNamespace(), run_index=4)  # type: ignore[arg-type]
    return result


@pytest.mark.req("BD-17", "DT-13", "FR-25")
def test_a_failure_that_persists_without_the_step_is_data_caused() -> None:
    spec = _probe_oracle()
    assert violation_without_trigger(spec, _control(OracleOutcome.MATCHED_FAILURE, [CHECK]))
    assert violation_without_trigger(spec, _control(OracleOutcome.DIFFERENT_FAILURE, [CHECK]))
    assert not violation_without_trigger(spec, _control(OracleOutcome.PASS, []))
    assert not violation_without_trigger(spec, _control(OracleOutcome.DIFFERENT_FAILURE, ["other-check"]))
    assert not violation_without_trigger(spec, _control(OracleOutcome.INCONCLUSIVE, [CHECK], preconditions=False))
    assert not violation_without_trigger(spec, make_result(OracleOutcome.INFRA_ERROR, is_negative_control=True))
    assert not violation_without_trigger(spec, None)


@pytest.mark.req("BD-17", "DT-13", "FR-25")
async def test_a_data_caused_handoff_is_decided_by_the_dataset_control_of_the_trigger() -> None:
    wf, calls = _workflow(_control(OracleOutcome.MATCHED_FAILURE, [CHECK]), make_result(OracleOutcome.PASS))
    control = await _choose(wf)
    assert calls == ["sequence", "dataset"]
    assert control is not None and control.outcome == OracleOutcome.PASS
    assert wf.negative_oracle is None, "the capsule replays the dataset control, not the sequence variant"
    assert DATA_NEGATIVE_NOTE in wf.limitations and SEQUENCE_NEGATIVE_NOTE not in wf.limitations
    replays = [
        make_result(OracleOutcome.MATCHED_FAILURE, run_index=i, reference_signature_id="ref-1") for i in (1, 2, 3)
    ]
    assert aggregate_verification(replays, control).verdict == Verdict.VERIFIED_REPRODUCTION


@pytest.mark.req("BD-17", "DT-13", "FR-25")
async def test_a_data_caused_handoff_without_a_passing_dataset_control_stays_unverified() -> None:
    replays = [
        make_result(OracleOutcome.MATCHED_FAILURE, run_index=i, reference_signature_id="ref-1") for i in (1, 2, 3)
    ]
    no_dataset, _ = _workflow(_control(OracleOutcome.MATCHED_FAILURE, [CHECK]), None)
    control = await _choose(no_dataset)
    assert control is not None and control.outcome == OracleOutcome.MATCHED_FAILURE
    assert no_dataset.negative_oracle is not None and SEQUENCE_NEGATIVE_NOTE in no_dataset.limitations
    assert aggregate_verification(replays, control).verdict != Verdict.VERIFIED_REPRODUCTION
    failing, _ = _workflow(
        _control(OracleOutcome.MATCHED_FAILURE, [CHECK]), _control(OracleOutcome.MATCHED_FAILURE, [CHECK])
    )
    control = await _choose(failing)
    assert aggregate_verification(replays, control).verdict != Verdict.VERIFIED_REPRODUCTION


@pytest.mark.req("BD-17", "DT-13", "FR-25")
@pytest.mark.parametrize(
    "sequence",
    [
        _control(OracleOutcome.PASS, []),
        _control(OracleOutcome.DIFFERENT_FAILURE, ["other-check"]),
        _control(OracleOutcome.INCONCLUSIVE, [CHECK], preconditions=False),
    ],
)
async def test_an_action_caused_handoff_keeps_the_sequence_control(sequence: OracleResult) -> None:
    wf, calls = _workflow(sequence, make_result(OracleOutcome.PASS))
    control = await _choose(wf)
    assert calls == ["sequence"], "a dataset control is never tried when the step is what fails"
    assert control is sequence
    assert wf.negative_oracle is not None and wf.negative_oracle.actions == []
    assert SEQUENCE_NEGATIVE_NOTE in wf.limitations
