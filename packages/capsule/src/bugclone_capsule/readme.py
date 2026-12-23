# SPDX-License-Identifier: Apache-2.0
"""Human documentation inside a capsule: README.md and reports/limitations.md (§11.3)."""

from __future__ import annotations

from bugclone_capsule.models import CapsuleInputs
from bugclone_domain.enums import CapsuleVariant, RunProfile


def _one_line(text: str) -> str:
    return " ".join(text.split())


def derived_limitations(inputs: CapsuleInputs) -> list[str]:
    """Limitations the capsule must always state, followed by caller-provided ones (deduplicated)."""
    items: list[str] = []
    if inputs.variant == CapsuleVariant.SOURCE_REFERENCE:
        target = inputs.source.commit or inputs.source.snapshot_sha256 or "the recorded revision"
        items.append(
            f"Requires an authorized checkout or approved snapshot of the exact source revision {target}; "
            "the capsule does not contain application source code."
        )
    else:
        items.append(
            "Contains distributable application source; offline replay additionally needs the pinned "
            "images or a populated dependency cache."
        )
    if inputs.device_target is not None:
        items.append(
            f"Replay runs on a {inputs.device_target.profile.platform} device host (see Prerequisites); "
            "the capsule does not contain the application builds or any platform SDK: the case and control "
            "builds must be present under the replaying host's device build root with the pinned digests, "
            "otherwise replay refuses before any device starts."
        )
    elif inputs.runtime.profile == RunProfile.HARDENED:
        items.append("Replay requires the hardened runner profile (gVisor runsc runtime).")
    elif inputs.runtime.profile == RunProfile.CLUSTER:
        items.append("Replay requires a cluster runner profile.")
    if inputs.verification.negative_control != "PASS":
        items.append(f"Negative control result: {inputs.verification.negative_control}.")
    if inputs.privacy.gate.value != "PASSED":
        items.append(f"Privacy export gate: {inputs.privacy.gate.value}; review reports/privacy-report.json.")
    items.append(
        "Test data is synthetic or sanitized; a passing privacy gate does not prove formal anonymity of the data."
    )
    seen: set[str] = set()
    out: list[str] = []
    for item in [*items, *inputs.limitations]:
        line = _one_line(item)
        if line and line not in seen:
            seen.add(line)
            out.append(line)
    return out


def render_limitations(limitations: list[str]) -> str:
    lines = ["# Known limitations", ""]
    lines += [f"- {item}" for item in limitations] or ["- None recorded."]
    return "\n".join(lines) + "\n"


def _container_sections(inputs: CapsuleInputs) -> list[str]:
    return [
        "## Replay",
        "",
        "Run the replay only through the BugClone safe runner, which verifies every hash before anything",
        "executes and starts a fresh isolated sandbox. Do not run the launch template or tests directly",
        "with `docker compose` or a test runner: generated tests and SQL are untrusted content.",
        "",
        "```bash",
        "bugclone capsule inspect <capsule>.bcz   # JSON summary, executes nothing",
        "bugclone replay <capsule>.bcz            # exit 10 = expected failure reproduced",
        "```",
        "",
        "## Prerequisites",
        "",
        "- BugClone CLI with a Docker-compatible runtime (Docker Engine with Compose v2).",
        f"- Runner profile: {inputs.runtime.profile.value}.",
    ]


_DEVICE_HOSTS = {
    "android": "a Linux host with KVM, the Android SDK platform-tools, the emulator and the system image named "
    "by the profile",
    "ios": "an authorized macOS host with Xcode, `xcrun simctl` and the simulator runtime named by the profile",
    "electron": "a Linux host with Node.js, Xvfb (`xvfb-run`) and the Electron runtime in the app's `node_modules`",
}


def _device_sections(inputs: CapsuleInputs) -> list[str]:
    target = inputs.device_target
    assert target is not None
    profile = target.profile
    return [
        "## Replay",
        "",
        "This is a device capsule: the replay drives a fresh device session through the BugClone device",
        "adapter, never a container. It verifies the capsule, checks the device prerequisites and the pinned",
        "build digests, then runs the approved oracle on the case build (fresh session, reset between",
        "replays) and once on the control build (negative control). No AI model is involved.",
        "",
        "```bash",
        "bugclone capsule inspect <capsule>.bcz   # JSON summary, executes nothing",
        "python -m bugclone_orchestrator replay <capsule>.bcz --device-builds <build root> --json",
        "# exit 10 = expected failure reproduced",
        "```",
        "",
        "## Prerequisites",
        "",
        f"- Device host: {_DEVICE_HOSTS[profile.platform]}.",
        f"- Device profile `{profile.profile_id}`: {profile.platform} {profile.os_version}, driver "
        f"{profile.automation_driver}, app `{profile.app_identifier}`"
        + (f", image `{profile.image_ref}`" if profile.image_ref and profile.platform != "electron" else "")
        + ".",
        f"- Case build `{target.case_build.path}` with digest `{target.case_build.sha256}`.",
        f"- Control build (negative control) `{target.control_build.path}` with digest "
        f"`{target.control_build.sha256}`.",
        "- Both builds under one directory passed as `--device-builds` (paths are relative to it).",
    ]


def render_readme(inputs: CapsuleInputs, limitations: list[str]) -> str:
    v = inputs.verification
    source = inputs.source
    lines: list[str] = [
        f"# BugClone capsule: {_one_line(inputs.title)}",
        "",
        f"- Capsule: `{inputs.capsule_id}`",
        f"- Case: `{inputs.case_id}`  Run: `{inputs.run_id}`",
        f"- Verdict: **{inputs.verdict.value}** ({v.matched_replays}/{v.total_replays} matched replays, "
        f"negative control {v.negative_control})",
        f"- Variant: {inputs.variant.value}",
        f"- Data mode: {inputs.data_mode.value}",
        f"- Created: {inputs.created_at.isoformat()} by BugClone {inputs.tool_version}",
        "",
        "## Expected result",
        "",
        _one_line(inputs.expected_result),
        "",
    ]
    lines += _device_sections(inputs) if inputs.device_target is not None else _container_sections(inputs)
    if inputs.runtime.images:
        lines.append("- Pinned images: " + ", ".join(f"`{img}`" for img in inputs.runtime.images) + ".")
    if inputs.variant == CapsuleVariant.SOURCE_REFERENCE:
        lines.append(
            "- Authorized access to the exact source revision "
            f"`{source.commit or source.snapshot_sha256 or 'recorded in app/source.lock.json'}`."
        )
    lines += ["- No AI model or model credentials are needed for replay.", ""]
    if inputs.experiments:
        lines += [
            "## Experiments",
            "",
            "Packaged as evidence under `evidence/experiments/`; each strict verdict comes from the",
            "verification gate for that experiment, the capsule verdict is decided separately.",
            "",
        ]
        for experiment in inputs.experiments:
            item = experiment.summary
            lines.append(
                f"- `{item.experiment_id}` {item.kind}: {_one_line(item.strict_verdict)} "
                f"({item.match_count}/{item.sample_count} matched)"
            )
        lines.append("")
    lines += [
        "## Known limitations",
        "",
    ]
    lines += [f"- {item}" for item in limitations]
    lines += [
        "",
        "## License and distribution",
        "",
        _one_line(inputs.license_note)
        if inputs.license_note
        else "Distribution of this capsule follows the license of the project it was produced from. "
        "A verified capsule is not permission to redistribute private code.",
        "",
        "## Cleanup",
        "",
        "The replay runner removes its sandbox containers, networks and volumes on every exit path.",
        "Remove leftovers of interrupted runs with `bugclone gc` (dry-run by default) and delete the",
        "extracted capsule directory when done.",
        "",
        "## Integrity",
        "",
        "`manifest.json` lists every file with its SHA-256 and size; `checksums.sha256` repeats them in",
        "`sha256sum` format. The manifest hash is SHA-256 over canonical JSON of the manifest without its",
        "`signature`; an optional Ed25519 signature attests the signer, not the truth of the claims.",
    ]
    return "\n".join(lines) + "\n"
