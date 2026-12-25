# Operations runbooks

Step-by-step procedures for people who run BugClone. The [operator guide](../operator-guide.md)
explains the deployment profiles, security settings and configuration; these runbooks say what to
type, in order, and how to check that it worked.

| Runbook | When |
|---|---|
| [Backup and restore](backup-restore.md) | Before every upgrade, on a schedule (NFR-19: at least every 24 h), and to move or recover an installation |
| [Upgrade and rollback](upgrade-rollback.md) | Moving to a new BugClone version, or back after a failed upgrade |
| [Incident cleanup](incident-cleanup.md) | Stuck runs, leftover sandboxes, a worker that died, a leaked token, a full disk |
| [Release procedure](release.md) | Maintainers: rehearsing and cutting a signed release; users: verifying downloads, images and the chart |
| [Third-party images](third-party-images.md) | Before an upgrade, when a scan reports a finding in PostgreSQL, Caddy, Temporal, Grafana, Prometheus or the Collector, or before you replace one of them with your own build |
| [External validation](external-validation.md) | Before GA: an outside person installs BugClone from the docs on a clean machine and runs the demos (GA steps 8.3, 8.4); checklist and report template; the automated variant installs from the docs on a clean runner and uses BugClone on other projects' services |

Conventions used in every runbook:

* `bugclone` is the default compose project; `just` recipes read `BUGCLONE_STACK_PROJECT` when you
  run more than one stack. Compose volume names are `<project>_<volume>`, for example
  `bugclone_bugclone-home`.
* Commands are written for a POSIX shell. On Windows run them in Git Bash or WSL, or translate the
  `$(date ...)` parts for PowerShell. Every Docker command also works from PowerShell.
* Never paste tokens, passwords or backup archives into tickets or chat. Backups contain restricted
  artifacts and private keys; store them like the BugClone home itself.
* Measured numbers come from `docs/evidence/`. They were measured by automated agents on one
  Windows 11 workstation (Docker Desktop); measure on your own hardware before relying on them.
