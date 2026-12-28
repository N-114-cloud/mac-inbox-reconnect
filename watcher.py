"""Reconnect one local Windows SMB directory using Windows' own credentials.

A server GUID is an accidental-mismatch check, not authentication. The Windows
redirector resolves the UNC separately. Use this only on trusted networks.
"""

import ctypes
import ipaddress
import json
import os
import re
import secrets
import socket
import stat
import struct
import threading
import time
from pathlib import Path

MUTEX_NAME = r"Local\MacInboxReconnect.Windows.v1"
_NETWORKS = tuple(
    map(
        ipaddress.ip_network,
        ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fe80::/10", "fc00::/7"),
    )
)
_HOST = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.local", re.ASCII | re.IGNORECASE
)
_RESERVED = re.compile(
    r"(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]|davwwwroot)", re.ASCII | re.IGNORECASE
)
_LOGIN_ERRORS = {
    5,
    65,
    86,
    1219,
    1317,
    1326,
    1327,
    1328,
    1329,
    1330,
    1331,
    1385,
    1793,
    1907,
    1909,
}


def _check_host(host: str) -> None:
    if (
        not isinstance(host, str)
        or not _HOST.fullmatch(host)
        or host.split(".")[0].isdigit()
    ):
        raise ValueError("Expected a computer name such as studio-mac.local")


def validate_target(target: str) -> str:
    """Accept a plain UNC with one .local host, a share and optional folders."""
    if (
        not isinstance(target, str)
        or not target.startswith("\\\\")
        or len(target) > 259
    ):
        raise ValueError(r"Expected \\computer.local\share or a folder below it")
    host, *parts = target[2:].split("\\")
    _check_host(host)
    if not parts:
        raise ValueError("Missing SMB share name")
    for part in parts:
        if (
            not part
            or part != part.strip()
            or part.endswith(".")
            or _RESERVED.fullmatch(part.partition(".")[0].rstrip())
            or not all(c.isalnum() or c in " ._-+()（）" for c in part)
        ):
            raise ValueError("Unsupported SMB share or folder name")
    return host.lower()


def _server_guid(family: int, addr: tuple) -> str:
    # SMB2 NEGOTIATE only. No login or share enumeration.
    header = b"\xfeSMB" + struct.pack("<HHIHH", 64, 0, 0, 0, 1) + bytes(48)
    dialects = (0x202, 0x210, 0x300, 0x302)
    req = header + struct.pack(
        "<HHHHI16sQHHHH",
        36,
        len(dialects),
        1,
        0,
        0,
        secrets.token_bytes(16),
        0,
        *dialects,
    )
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.settimeout(2)
        sock.connect(addr)
        sock.sendall(len(req).to_bytes(4, "big") + req)
        reply = bytearray()
        deadline = time.monotonic() + 2
        while len(reply) < 92:
            sock.settimeout(max(0, deadline - time.monotonic()))
            data = sock.recv(92 - len(reply))
            if not data:
                raise OSError("Incomplete SMB response")
            reply.extend(data)
    if not (
        reply[0] == 0
        and int.from_bytes(reply[:4], "big") >= 128
        and reply[4:10] == b"\xfeSMB\x40\x00"
        and reply[12:18] == bytes(6)
        and reply[20] & 1
        and reply[68:70] == b"A\x00"
        and int.from_bytes(reply[72:74], "little") in dialects
        and any(reply[76:92])
    ):
        raise OSError("Invalid SMB negotiation response")
    return reply[76:92].hex()


class _Mismatch(ValueError):
    pass


def discover(host: str) -> str:
    """Require all resolved addresses to be local and report the same GUID."""
    _check_host(host)
    answers = socket.getaddrinfo(host, 445, type=socket.SOCK_STREAM)
    if not answers:
        raise OSError("No local address")
    endpoints = {}
    for family, _, _, _, addr in answers:
        ip = ipaddress.ip_address(addr[0].split("%")[0])
        if not any(ip in block for block in _NETWORKS):
            raise ValueError("Non-local SMB address")
        endpoints[family, addr] = None
    guids = {_server_guid(family, addr) for family, addr in endpoints}
    if len(guids) != 1:
        raise _Mismatch("Different SMB servers returned for this name")
    return guids.pop()


def _valid_guid(guid: str) -> bool:
    return (
        isinstance(guid, str)
        and bool(re.fullmatch("[0-9a-f]{32}", guid))
        and guid != "0" * 32
    )


def connect(target: str, guid: str) -> str:
    """Check the server before asking Windows for directory metadata."""
    try:
        host = validate_target(target)
        if not _valid_guid(guid) or discover(host) != guid:
            return "server-changed"
        if stat.S_ISDIR(os.stat(target).st_mode):
            return "ready"
    except _Mismatch:
        return "server-changed"
    except (ValueError, OSError) as exc:
        if getattr(exc, "winerror", None) in _LOGIN_ERRORS:
            return "login-required"
    return "unavailable"


def _status(folder: Path, state: str, registered: bool) -> None:
    mode = "network-events" if registered else "timer"
    try:
        (folder / "status.txt").write_text(
            time.strftime("%Y-%m-%d %H:%M:%S ") + state + " " + mode + "\n",
            encoding="utf-8",
        )
    except OSError:
        pass


def _monitor(
    folder: Path, changed: threading.Event, registered: bool, manual: threading.Event
) -> None:
    try:
        config = json.loads((folder / "config.json").read_text(encoding="utf-8-sig"))
        target, guid = config["target"], config["guid"]
        validate_target(target)
        if not _valid_guid(guid):
            raise ValueError("Invalid GUID")
    except (OSError, KeyError, TypeError, ValueError):
        _status(folder, "invalid-config", registered)
        return

    retry = 4
    while True:
        time.sleep(2)  # Let a burst of address changes settle.
        if (folder / "stop").exists():
            return
        changed.clear()
        manual.clear()
        state = connect(target, guid)
        _status(folder, state, registered)
        if state == "login-required":
            # Discard address churn during a failed login, but keep a user
            # request that arrived while Windows was checking the share.
            changed.clear()
            if manual.is_set():
                retry = 4
                continue
            delay = None
        elif state == "ready":
            retry = 4
            delay = 600 if registered else 60
        else:
            delay, retry = retry, min(120, retry * 2)
        if changed.wait(delay):
            retry = 4


def _run(folder: Path, changed: threading.Event, registered: bool) -> None:
    # Windows UNC accesses can block for much longer than a second. Keep the
    # control loop responsive to uninstall even when the redirector is waiting.
    manual = threading.Event()
    worker = threading.Thread(
        target=_monitor, args=(folder, changed, registered, manual), daemon=True
    )
    worker.start()
    while worker.is_alive():
        if (folder / "stop").exists():
            return
        marker = folder / "retry"
        if marker.is_file():
            try:
                marker.unlink()
            except OSError:
                pass
            else:
                manual.set()
                changed.set()
        worker.join(1)


def main() -> None:
    if os.name != "nt":
        raise SystemExit("This watcher runs on Windows.")
    folder = Path(__file__).resolve().parent
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    kernel.CreateMutexW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    lock = kernel.CreateMutexW(None, 0, MUTEX_NAME)
    if not lock:
        return
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel.CloseHandle(lock)
        return
    changed = threading.Event()
    callback_type = ctypes.WINFUNCTYPE(
        None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int
    )
    callback = callback_type(lambda *_: changed.set())
    iphlp = ctypes.WinDLL("iphlpapi")
    hook = iphlp.NotifyUnicastIpAddressChange
    hook.argtypes = [
        ctypes.c_ushort,
        callback_type,
        ctypes.c_void_p,
        ctypes.c_ubyte,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    handle = ctypes.c_void_p()
    registered = hook(0, callback, None, 0, ctypes.byref(handle)) == 0
    try:
        _run(folder, changed, registered)
    finally:
        if registered:
            iphlp.CancelMibChangeNotify2.argtypes = [ctypes.c_void_p]
            iphlp.CancelMibChangeNotify2(handle)
        kernel.CloseHandle(lock)


if __name__ == "__main__":
    main()
