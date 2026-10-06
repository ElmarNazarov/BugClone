# Demo scripts

## `setup_demo_repos.py`

Builds `{BUGCLONE_HOME}/demo-repos/<demo>` (default `~/.bugclone`) for each app in `examples/`:
commit 1 is the bugged revision, commit 2 applies the demo's `patches/*.patch`. Commits use the
fictional identity `BugClone Demo <demo@example.invalid>` and fixed dates, so the SHAs are
reproducible. Git runs with an empty global configuration (no user hooks, no signing).

```sh
uv run python scripts/demo/setup_demo_repos.py [--home DIR] [--demo NAME ...]
```

Prints `{"<demo>": {"path", "bugged_sha", "fixed_sha"}}` as JSON on stdout, with progress
(`created` / `unchanged` / `replaced`) on stderr. Reruns are idempotent:

* an up-to-date repository is left alone;
* an outdated or locally modified demo repository (one that contains only demo-identity commits)
  is rebuilt;
* any other existing directory is never touched (exit code 2).

Exit code 3 means git is missing or a git step failed.
