"""Offline tests. No network access or Windows credentials required."""

import json
import socket
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import watcher

HOST = "studio-mac.local"
TARGET = r"\\studio-mac.local\Shared\收件箱"
GUID = "0123456789abcdef" * 2
IPV4 = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.22.33.44", 445))
IPV6 = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::abcd", 445, 0, 7))


class TargetTests(unittest.TestCase):
    def test_normal_paths(self):
        for target in (
            TARGET,
            r"\\Studio-MAC.local\Inbox",
            r"\\Studio-MAC.LOCAL\Photos (2026)\冬季_1.3",
        ):
            self.assertEqual(watcher.validate_target(target), HOST)

    def test_reject_unexpected_names(self):
        for target in (
            None,
            "",
            r"C:\inbox",
            r"\\?\UNC\studio-mac.local\Inbox",
            r"\\.\UNC\studio-mac.local\Inbox",
            r"\\studio-mac.local",
            r"\\other.example\Inbox",
            r"\\-studio.local\Inbox",
            r"\\studio.local@SSL\Inbox",
            r"\\10.22.33.44\Inbox",
            r"\\10.22.33.44.local\Inbox",
            r"\\studio-mac.local\ADMIN$",
            r"\\studio-mac.local\C$",
            r"\\studio-mac.local\DAVWWWROOT",
            r"\\studio-mac.local\Inbox\..\other",
            TARGET + "\\",
            TARGET + r"\\more",
            TARGET + r"\CON.txt",
            TARGET + r"\lpt¹",
            TARGET + r"\file:alternate",
            TARGET + r"\%TEMP%",
            TARGET + " ",
            TARGET + ".",
            TARGET + "\n",
            TARGET + "/",
            TARGET + "@",
            TARGET + "x" * 260,
        ):
            with self.subTest(target=target), self.assertRaises(ValueError):
                watcher.validate_target(target)

    def test_invalid_input_makes_no_network_calls(self):
        with (
            patch("watcher.socket.getaddrinfo") as dns,
            patch("watcher.os.stat") as access,
        ):
            with self.assertRaises(ValueError):
                watcher.discover("outside.example")
            self.assertEqual(watcher.connect("invalid", GUID), "unavailable")
            self.assertEqual(watcher.connect(TARGET, "0" * 32), "server-changed")
            dns.assert_not_called()
            access.assert_not_called()


class DiscoveryTests(unittest.TestCase):
    def test_only_negotiate_and_parse_fragmented_response(self):
        response = bytearray(92)
        response[:4] = (128).to_bytes(4, "big")
        response[4:10] = b"\xfeSMB\x40\x00"
        response[20] = 1
        response[68] = 65
        response[72:74] = b"\x02\x03"
        response[76:92] = bytes.fromhex(GUID)
        with patch("watcher.socket.socket") as factory:
            sock = factory.return_value.__enter__.return_value
            sock.recv.side_effect = [response[:22], response[22:]]
            self.assertEqual(watcher._server_guid(IPV4[0], IPV4[4]), GUID)
            sock.connect.assert_called_once_with(IPV4[4])
            sock.sendall.assert_called_once()
            request = sock.sendall.call_args.args[0]
            self.assertEqual(int.from_bytes(request[:4], "big"), len(request) - 4)
            self.assertEqual(request[4:8], b"\xfeSMB")
            self.assertEqual(request[16:18], bytes(2))  # SMB2 NEGOTIATE
            self.assertEqual(request[68:72], b"\x24\x00\x04\x00")
            self.assertEqual(len(request), 4 + 64 + 36 + 8)

    def test_bad_server_replies_are_rejected(self):
        with patch("watcher.socket.socket") as factory:
            sock = factory.return_value.__enter__.return_value
            for response in ([b""], [b"short", b""], [bytes(92)]):
                sock.recv.side_effect = response
                with self.assertRaises(OSError):
                    watcher._server_guid(IPV4[0], IPV4[4])

    def test_all_local_addresses_must_agree(self):
        with (
            patch("watcher.socket.getaddrinfo", return_value=[IPV4, IPV4, IPV6]),
            patch("watcher._server_guid", return_value=GUID) as identify,
            patch("watcher.os.stat") as access,
        ):
            self.assertEqual(watcher.discover(HOST), GUID)
            self.assertEqual(identify.call_count, 2)
            identify.side_effect = [GUID, "f" * 32]
            self.assertEqual(watcher.connect(TARGET, GUID), "server-changed")
            access.assert_not_called()

    def test_outside_addresses_abort_before_any_connection(self):
        with (
            patch("watcher.socket.getaddrinfo") as dns,
            patch("watcher._server_guid") as identify,
            patch("watcher.os.stat") as access,
        ):
            for addr in ("192.0.2.3", "127.0.0.1", "100.64.1.1", "::1", "2001:db8::1"):
                family = socket.AF_INET6 if ":" in addr else socket.AF_INET
                dns.return_value = [IPV4, (family, 1, 6, "", (addr, 445))]
                self.assertEqual(watcher.connect(TARGET, GUID), "unavailable")
            dns.return_value = []
            self.assertEqual(watcher.connect(TARGET, GUID), "unavailable")
            identify.assert_not_called()
            access.assert_not_called()

    def test_pinned_identity_and_reconnection(self):
        with (
            patch("watcher.discover", side_effect=[GUID, OSError(), "a" * 32, GUID]),
            patch("watcher.os.stat", return_value=Mock(st_mode=stat.S_IFDIR)) as access,
        ):
            self.assertEqual(
                [watcher.connect(TARGET, GUID) for _ in range(4)],
                ["ready", "unavailable", "server-changed", "ready"],
            )
            self.assertEqual(access.call_args_list, [call(TARGET), call(TARGET)])

    def test_login_failure_and_non_directory(self):
        login_error = OSError("login")
        login_error.winerror = 1326
        with (
            patch("watcher.discover", return_value=GUID),
            patch(
                "watcher.os.stat", side_effect=[login_error, Mock(st_mode=stat.S_IFREG)]
            ),
        ):
            self.assertEqual(watcher.connect(TARGET, GUID), "login-required")
            self.assertEqual(watcher.connect(TARGET, GUID), "unavailable")


class MonitorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.config = self.folder / "config.json"
        self.config.write_text(
            json.dumps({"target": TARGET, "guid": GUID}), encoding="utf-8"
        )

    def test_bad_config_stops_before_connect(self):
        self.config.write_text("{}", encoding="utf-8")
        with patch("watcher.connect") as check:
            watcher._monitor(self.folder, threading.Event(), True, threading.Event())
            check.assert_not_called()
        self.assertIn(
            "invalid-config network-events", (self.folder / "status.txt").read_text()
        )

    def test_retry_delay_and_wait_for_manual_or_network_event(self):
        states = ["unavailable"] * 7 + ["ready", "login-required", "ready"]
        changed = Mock()

        def wait_for_event(delay):
            if changed.wait.call_count == len(states):
                (self.folder / "stop").touch()
            return delay is None

        changed.wait.side_effect = wait_for_event
        with (
            patch("watcher.time.sleep"),
            patch("watcher.connect", side_effect=states) as check,
        ):
            watcher._monitor(self.folder, changed, True, threading.Event())
        self.assertEqual(check.call_count, len(states))
        self.assertEqual(
            changed.wait.call_args_list,
            [call(t) for t in (4, 8, 16, 32, 64, 120, 120, 600, None, 600)],
        )
        self.assertIn("ready network-events", (self.folder / "status.txt").read_text())

    def test_timer_mode_rechecks_without_network_hook(self):
        changed = Mock()
        changed.wait.side_effect = lambda delay: (self.folder / "stop").touch()
        with (
            patch("watcher.time.sleep"),
            patch("watcher.connect", return_value="ready"),
        ):
            watcher._monitor(self.folder, changed, False, threading.Event())
        changed.wait.assert_called_once_with(60)
        self.assertIn("ready timer", (self.folder / "status.txt").read_text())

    def test_manual_retry_during_login_is_consumed_exactly_once(self):
        changed = Mock()
        manual = threading.Event()
        changed.wait.side_effect = lambda delay: (self.folder / "stop").touch()

        def failed_login(target, guid):
            if check.call_count == 1:
                manual.set()
            changed.set()
            return "login-required"

        with (
            patch("watcher.time.sleep"),
            patch("watcher.connect", side_effect=failed_login) as check,
        ):
            watcher._monitor(self.folder, changed, True, manual)
        self.assertEqual(check.call_count, 2)
        self.assertFalse(manual.is_set())
        changed.wait.assert_called_once_with(None)

    def test_stop_and_explicit_retry(self):
        changed = threading.Event()
        (self.folder / "retry").touch()

        def simulate_wait(folder, event, registered, manual):
            if event.wait(3) and manual.is_set():
                (folder / "stop").touch()

        with patch("watcher._monitor", side_effect=simulate_wait):
            watcher._run(self.folder, changed, False)
        self.assertTrue((self.folder / "stop").exists())
        self.assertFalse((self.folder / "retry").exists())

    def test_stop_does_not_wait_for_blocked_traffic(self):
        (self.folder / "stop").touch()
        released = threading.Event()
        done = threading.Event()

        def blocked(*args):
            released.wait(3)
            done.set()

        with patch("watcher._monitor", side_effect=blocked):
            try:
                watcher._run(self.folder, threading.Event(), True)
                self.assertFalse(done.is_set())
            finally:
                released.set()
                self.assertTrue(done.wait(3))


if __name__ == "__main__":
    unittest.main()
