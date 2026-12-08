"""Browser engines of the browser-runner image (FP-07 cross-browser runs).

``DockerRunner.browser_engines()`` starts the image once with ``--probe`` (hardened, without any
network) and reports, per engine, whether it launches and its exact version, plus the Playwright
version and the image digest. A cross-browser experiment judges every engine separately and blocks an
engine that cannot run with the exact image and reason instead of simulating it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from bugclone_domain.canonical import content_hash

ENGINES = ("chromium", "firefox", "webkit")
MAX_PROBE_OUTPUT = 64 * 1024


@dataclass(frozen=True)
class BrowserEngine:
    """One engine of one browser-runner image."""

    name: str
    image: str
    available: bool
    version: str | None = None
    playwright_version: str | None = None
    image_digest: str | None = None
    error: str | None = None
    remediation: str | None = None

    def profile(self) -> dict[str, Any]:
        """The exact engine profile an arm ran with (recorded next to its verdict)."""
        return {
            "browser": self.name,
            "browser_version": self.version,
            "playwright_version": self.playwright_version,
            "image": self.image,
            "image_digest": self.image_digest,
        }

    def fingerprint(self) -> str:
        return content_hash(self.profile())

    def blocked_reason(self) -> str:
        return f"{self.name} cannot run in {self.image}: {self.error or 'engine unavailable'}"


@dataclass(frozen=True)
class EngineReport:
    image: str
    image_digest: str | None
    playwright_version: str | None
    engines: dict[str, BrowserEngine] = field(default_factory=dict)

    def engine(self, name: str) -> BrowserEngine:
        found = self.engines.get(name)
        if found is not None:
            return found
        return BrowserEngine(
            name=name,
            image=self.image,
            available=False,
            image_digest=self.image_digest,
            playwright_version=self.playwright_version,
            error="the image did not report this engine",
            remediation="rebuild the browser-runner image (infrastructure/runner-images/browser-runner)",
        )


def unavailable_report(image: str, error: str, remediation: str) -> EngineReport:
    engines = {
        name: BrowserEngine(name=name, image=image, available=False, error=error, remediation=remediation)
        for name in ENGINES
    }
    return EngineReport(image=image, image_digest=None, playwright_version=None, engines=engines)


def parse_probe(stdout: str, *, image: str, image_digest: str | None) -> EngineReport:
    """Validate the ``--probe`` JSON report; anything malformed makes the engines unavailable."""
    text = stdout.strip()
    try:
        doc = json.loads(text[text.index("{") :] if "{" in text else text)
    except ValueError:
        return unavailable_report(image, "the browser probe printed no JSON report", REBUILD)
    if not isinstance(doc, dict) or not isinstance(doc.get("browsers"), list):
        return unavailable_report(image, "the browser probe report is malformed", REBUILD)
    playwright = doc.get("playwright_version")
    playwright = str(playwright)[:40] if isinstance(playwright, str) else None
    engines: dict[str, BrowserEngine] = {}
    for entry in doc["browsers"]:
        if not isinstance(entry, dict) or entry.get("browser") not in ENGINES:
            continue
        name = str(entry["browser"])
        version = entry.get("version")
        error = entry.get("error")
        remediation = entry.get("remediation")
        available = entry.get("available") is True and isinstance(version, str) and bool(version)
        engines[name] = BrowserEngine(
            name=name,
            image=image,
            available=available,
            version=str(version)[:60] if isinstance(version, str) and version else None,
            playwright_version=playwright,
            image_digest=image_digest,
            error=None if available else (str(error)[:300] if isinstance(error, str) and error else "not available"),
            remediation=None if available else (str(remediation)[:300] if isinstance(remediation, str) else None),
        )
    return EngineReport(image=image, image_digest=image_digest, playwright_version=playwright, engines=engines)


REBUILD = "rebuild the browser-runner image (infrastructure/runner-images/browser-runner)"
