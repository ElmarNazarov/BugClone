---
feature: 019-source-analysis-fix-lab
---

# Tasks: Source investigation, fix laboratory and model ecosystem

## Tasks

### SOURCE-01 Commit-bound code index

- **Requirements:** FP-16, FT-13
- **Depends on:** none
- **Files:** packages/analysis/
- **Verify:** `uv run python -m pytest packages/analysis -q`
- **Status:** planned

### SOURCE-02 Fix laboratory

- **Requirements:** FP-17, FT-12
- **Depends on:** SOURCE-01
- **Files:** packages/analysis/, workers/orchestrator/
- **Verify:** `uv run python -m pytest packages/analysis -q`
- **Status:** planned

### SOURCE-03 Developer platform

- **Requirements:** FP-23, FT-19
- **Depends on:** none
- **Files:** packages/sdk-python/, packages/sdk-typescript/, mcp/server/
- **Verify:** `uv run python -m pytest packages/sdk-python mcp/server -q`
- **Status:** planned
