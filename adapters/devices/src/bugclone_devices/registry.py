# SPDX-License-Identifier: Apache-2.0
"""Profile-driven adapter selection and manifests of all device adapters."""

from __future__ import annotations

from bugclone_devices.android import AndroidEmulatorAdapter, android_manifest
from bugclone_devices.base import DeviceAdapter
from bugclone_devices.commands import CommandRunner
from bugclone_devices.electron import ElectronAdapter, electron_manifest
from bugclone_devices.ios import IosSimulatorAdapter, ios_manifest
from bugclone_devices.models import DeviceConfig
from bugclone_domain.models.platform import AdapterManifest, CapabilityReport, DeviceProfile


def adapter_for(
    profile: DeviceProfile, config: DeviceConfig, runner: CommandRunner | None = None, *, host: str | None = None
) -> DeviceAdapter:
    if profile.platform == "android":
        return AndroidEmulatorAdapter(config, runner, host=host)
    if profile.platform == "ios":
        return IosSimulatorAdapter(config, runner, host=host)
    return ElectronAdapter(config, runner, host=host)


async def preflight_profile(
    profile: DeviceProfile, config: DeviceConfig, runner: CommandRunner | None = None, *, host: str | None = None
) -> list[CapabilityReport]:
    """Prerequisite validation before execution (§19.4: never claim portable-to-any-host)."""
    return await adapter_for(profile, config, runner, host=host).preflight(profile)


def list_device_adapters() -> list[AdapterManifest]:
    return [android_manifest(), ios_manifest(), electron_manifest()]
