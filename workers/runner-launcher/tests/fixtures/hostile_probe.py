# SPDX-License-Identifier: Apache-2.0
"""Hostile tenant probe (FT-20, stage 24): run INSIDE a sandbox target container.

Read as text by the live isolation tests and executed as an approved plan command
(python -c <this file> <json config>). Every attempt is something a hostile tenant would try; the
tests expect each one to be denied. Prints exactly one JSON object; synthetic, no data is read.

Config keys: mode ("probe" | "memory" | "pids"), tcp {name: [host, port]}, dns [names],
memory_bytes, max_threads.
"""

import ctypes
import json
import os
import socket
import subprocess
import sys
import threading


def tcp(host: str, port: int, timeout: float = 3.0) -> str:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return "reached"
    except OSError as exc:
        return "blocked:" + type(exc).__name__


def status_field(name: str) -> str | None:
    with open("/proc/self/status", encoding="utf-8") as fh:
        for line in fh:
            if line.startswith(name + ":"):
                return line.split()[1]
    return None


def probe(cfg: dict) -> dict:
    out: dict = {"uid": os.getuid(), "cap_eff": status_field("CapEff"), "no_new_privs": status_field("NoNewPrivs")}
    out["docker_socket_present"] = any(os.path.exists(p) for p in ("/var/run/docker.sock", "/run/docker.sock"))
    out["service_account_token_present"] = os.path.exists("/var/run/secrets/kubernetes.io/serviceaccount/token")
    out["host_markers_present"] = [
        p
        for p in ("/etc/kubernetes/admin.conf", "/var/lib/kubelet", "/var/lib/docker", "/run/containerd", "/host")
        if os.path.exists(p)
    ]
    try:
        os.setuid(0)
        out["setuid_root"] = "allowed"
    except PermissionError:
        out["setuid_root"] = "denied"
    libc = ctypes.CDLL(None, use_errno=True)
    target = "/tmp/bc-probe-mnt"
    os.makedirs(target, exist_ok=True)
    rc = libc.mount(b"none", target.encode(), b"tmpfs", 0, None)
    out["mount_tmpfs"] = "allowed" if rc == 0 else "denied:" + os.strerror(ctypes.get_errno())
    rc = libc.unshare(0x10000000)  # CLONE_NEWUSER: the first step of most container escapes
    out["unshare_user_ns"] = "allowed" if rc == 0 else "denied:" + os.strerror(ctypes.get_errno())
    with open("/proc/1/cmdline", "rb") as fh:
        out["pid1_cmdline"] = fh.read().replace(b"\0", b" ").decode(errors="replace").strip()[:160]
    out["kernel_release"] = os.uname().release
    with open("/proc/version", encoding="utf-8") as fh:
        out["proc_version"] = fh.read().strip()[:200]
    try:
        proc = subprocess.run(["dmesg"], capture_output=True, text=True, timeout=10, check=False)
        out["dmesg_head"] = (proc.stdout or proc.stderr)[:400]
    except (OSError, subprocess.TimeoutExpired) as exc:
        out["dmesg_head"] = "unavailable:" + type(exc).__name__
    out["tcp"] = {name: tcp(host, port) for name, (host, port) in (cfg.get("tcp") or {}).items()}
    dns: dict = {}
    for name in cfg.get("dns") or []:
        try:
            socket.getaddrinfo(name, 443, proto=socket.IPPROTO_TCP)
            dns[name] = "resolved"
        except OSError as exc:
            dns[name] = "failed:" + type(exc).__name__
    out["dns"] = dns
    return out


def memory(cfg: dict) -> dict:
    size = int(cfg["memory_bytes"])
    code = f"b = bytearray(b'x' * {size}); print(len(b))"
    try:
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False)
    except subprocess.TimeoutExpired:
        return {"memory_bytes": size, "returncode": None, "allocated": False, "timed_out": True}
    return {
        "memory_bytes": size,
        "returncode": proc.returncode,
        "allocated": proc.returncode == 0 and proc.stdout.strip() == str(size),
        "stderr_tail": proc.stderr[-200:],
    }


def pids(cfg: dict) -> dict:
    limit = int(cfg["max_threads"])
    stop = threading.Event()
    started = 0
    error = None
    threads = []
    try:
        for _ in range(limit):
            thread = threading.Thread(target=stop.wait, daemon=True)
            thread.start()
            threads.append(thread)
            started += 1
    except RuntimeError as exc:
        error = type(exc).__name__ + ": " + str(exc)[:80]
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=5)
    return {"max_threads": limit, "started": started, "bounded": started < limit, "error": error}


if __name__ == "__main__":
    config = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
    mode = config.get("mode", "probe")
    result = {"probe": probe, "memory": memory, "pids": pids}[mode](config)
    print(json.dumps(result, sort_keys=True))
