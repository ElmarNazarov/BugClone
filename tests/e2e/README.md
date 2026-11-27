# Whole-stack end-to-end tests

`test_stack_e2e.py` (marks `docker`, `e2e`, `slow`) runs the product the way an operator does:

1. It checks the stack images (`bugclone/{api,worker,web,mcp,runner}:dev`). If any is missing,
   the test is skipped with "run `just build-images`".
2. It starts `infrastructure/compose/compose.local.yaml` under its own project
   `bctest-stack-<random>`. All published ports are ephemeral loopback ports (never 7460-7462),
   `BUGCLONE_HOME` is a short temporary directory and `BUGCLONE_WORKER_ID` equals the project name.
   The command is `docker compose up -d --wait`, followed by a personal operator token minted
   inside the API container.
3. It probes the front doors:
   * API `/readyz`;
   * web `/` (redirects to `/login`), then `/login` (HTML with the security headers);
   * MCP `/mcp`: `initialize` is 401 without a token and returns `serverInfo.name == "bugclone"`
     with one.
4. It runs `scripts/demo/run_demo.py` in-process with `--yes` semantics against the stack:
   * the run ends `VERIFIED_REPRODUCTION`, with every replay matched and the negative control `PASS`;
   * the minimal dataset is smaller than the baseline;
   * the capsule is downloaded and its signature is verified with the stack's public key;
   * the offline replay ends `VERIFIED_REPRODUCTION`, matches the capsule and passes the negative
     control;
   * the fix is `VERIFIED_ON_PATCH` on the patched commit.
5. It runs `docker compose down --volumes` and removes the worker's labelled sandboxes. The test
   asserts that no container, network or volume of the project (by compose label or by name) and
   no resource labelled with its worker id is left. A failed run still tears down in `finally`.

```sh
just e2e                                  # uv run python -m pytest -q tests/e2e -m e2e
uv run python -m pytest -q tests/e2e -m e2e -s   # also print the demo log and the timings
```

`test_stack_tooling.py` holds unit tests of the same tooling with no Docker and no API, so they run
in the default suite:

* compose argv and environment isolation;
* `BLOCKED` without images or without the Grafana password;
* private token writes;
* the demo's approval handling (operator decision bound to the reviewed scope hash, blocking
  without a terminal or `--yes`, rejection on decline, one decision per approval);
* the typed exit codes;
* the summary.

## Decisions

1. **One sequential test for the whole flow.** Up, probes, demo and teardown are steps of one
   function, so the teardown assertion runs after the demo and the order never depends on the test
   runner.
2. **Scripts are imported from `scripts/`**, not copied. `conftest.py` puts `scripts/dev` and
   `scripts/demo` on `sys.path` for the session and removes the modules afterwards.
3. **Temporary homes are removed with a read-only-aware `rmtree`.** Git writes its objects
   read-only, and Windows refuses to delete them. The fixture asserts that the directory is gone.
