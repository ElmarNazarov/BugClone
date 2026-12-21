# SPDX-License-Identifier: Apache-2.0
"""In-sandbox executor (runs inside the ``bugclone/runner`` image).

``python -m bugclone_runner.sandbox_exec --plan /in/plan.json --context /in/context.json --out /out/receipt.json``
"""

from bugclone_runner.sandbox_exec.executor import PlanExecutor, execute_plan

__all__ = ["PlanExecutor", "execute_plan"]
