# SPDX-License-Identifier: Apache-2.0
"""BugClone device adapters: Android emulator, iOS simulator and Electron runtimes (FP-18..FP-20).

Every adapter is driven by a domain ``DeviceProfile`` and validates host prerequisites in ``preflight()``
before anything starts; a host without the required SDK reports a typed ``BLOCKED`` result with remediation.
"""

from bugclone_devices.android import AndroidEmulatorAdapter
from bugclone_devices.base import ActionFailed, DeviceAdapter
from bugclone_devices.electron import ElectronAdapter, ElectronDriverClient
from bugclone_devices.ios import IosSimulatorAdapter
from bugclone_devices.models import DeviceAction, DeviceConfig, DeviceSelector, DeviceSession, DeviceUnavailable
from bugclone_devices.registry import adapter_for, list_device_adapters, preflight_profile

__all__ = [
    "ActionFailed",
    "AndroidEmulatorAdapter",
    "DeviceAction",
    "DeviceAdapter",
    "DeviceConfig",
    "DeviceSelector",
    "DeviceSession",
    "DeviceUnavailable",
    "ElectronAdapter",
    "ElectronDriverClient",
    "IosSimulatorAdapter",
    "adapter_for",
    "list_device_adapters",
    "preflight_profile",
]
