"""Use a temporary directory. Do not touch the real desktop, startup or LAN."""

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import manage

TARGET = r"\\Studio-Mac.local\MacInbox\中文 示例"
GUID = "12345678" * 4


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.base = self.root / "runtime"
        self.desktop = self.root / "Mac 收件箱.lnk"
        self.startup = self.root / "Mac Inbox Reconnect.lnk"
        self.layout = self.base, self.desktop, self.startup
        self.pythonw = self.root / "pythonw.exe"
        self.pythonw.touch()
        self.share = self.root / "share"
        self.share.mkdir()
        self.stack.enter_context(patch("manage.active", return_value=False))
        self.launch = self.stack.enter_context(patch("manage.launch"))
        self.discover = self.stack.enter_context(
            patch.object(manage.watcher, "discover", return_value=GUID)
        )
        self.connect = self.stack.enter_context(
            patch.object(manage.watcher, "connect", return_value="ready")
        )

        def fake_shell(code, **values):
            self.assertNotIn(TARGET, code)
            self.assertNotIn(str(self.root), code)
            Path(values["INBOX_LINK"]).write_text(
                values["INBOX_TARGET"] + " " + values["INBOX_ARGS"], encoding="utf-8"
            )

        self.shell = self.stack.enter_context(
            patch("manage.powershell", side_effect=fake_shell)
        )

    def install(self):
        with patch("manage.probe") as probe:
            manage.install(self.layout, TARGET, self.pythonw)
            probe.assert_called_once_with(Path(TARGET))

    def test_install_uninstall(self):
        self.install()
        self.launch.assert_called_once_with(self.startup)
        self.assertIn(TARGET, self.desktop.read_text(encoding="utf-8"))
        self.assertIn('-I -B "', self.startup.read_text(encoding="utf-8"))
        cfg = manage.read_config(self.base)
        self.assertEqual(cfg["target"], TARGET)
        self.assertEqual(cfg["guid"], GUID)
        self.assertEqual(
            set(cfg), {"app", "target", "guid", "desktop", "startup", "script"}
        )
        manage.uninstall(self.layout)
        self.assertFalse(any(p.exists() for p in self.layout))

    def test_existing_entry_refused(self):
        for entry in self.layout:
            entry.write_bytes(b"original")
            with self.assertRaises(FileExistsError):
                self.install()
            self.assertEqual(entry.read_bytes(), b"original")
            entry.unlink()
        self.discover.assert_not_called()

    def test_refuse_unverified_or_unavailable(self):
        for state in ("unavailable", "login-required", "server-changed"):
            self.connect.return_value = state
            with self.assertRaises(RuntimeError):
                self.install()
            self.assertFalse(any(p.exists() for p in self.layout))
        self.shell.assert_not_called()

    def test_partial_setup_rolled_back(self):
        real = self.shell.side_effect

        def fail_second(code, **values):
            if values["INBOX_ARGS"]:
                raise OSError("shortcut unavailable")
            real(code, **values)

        self.shell.side_effect = fail_second
        with self.assertRaises(OSError):
            self.install()
        self.assertFalse(any(p.exists() for p in self.layout))
        self.launch.assert_not_called()

    def test_changed_shortcut_survives_rollback(self):
        def fail(_):
            self.desktop.write_bytes(b"mine")
            raise RuntimeError("no watcher")

        self.launch.side_effect = fail
        with self.assertRaises(RuntimeError):
            self.install()
        self.assertEqual(self.desktop.read_bytes(), b"mine")
        self.assertFalse(self.startup.exists())
        self.assertFalse(self.base.exists())

    def test_uninstall_preserves_changed_entry_and_unknown_file(self):
        self.install()
        self.desktop.write_bytes(b"mine")
        note = self.base / "note.txt"
        note.write_bytes(b"keep me")
        manage.uninstall(self.layout)
        self.assertEqual(self.desktop.read_bytes(), b"mine")
        self.assertEqual(note.read_bytes(), b"keep me")
        self.assertFalse(self.startup.exists())

    def test_modified_script_refused(self):
        self.install()
        (self.base / "watcher.py").write_bytes(b"mine")
        with self.assertRaises(RuntimeError):
            manage.uninstall(self.layout)
        self.assertTrue(all(p.exists() for p in self.layout))

    def test_foreign_config_refused(self):
        self.base.mkdir()
        data = self.base / "config.json"
        data.write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            manage.uninstall(self.layout)
        self.assertTrue(data.exists())

    def test_probe_cleans_only_its_own_file(self):
        original = self.share / "photo.txt"
        original.write_bytes(b"original")
        manage.probe(self.share)
        self.assertEqual(list(self.share.iterdir()), [original])
        self.assertEqual(original.read_bytes(), b"original")
        with patch("manage.secrets.token_hex", return_value="unique"):
            collision = self.share / "MacInbox-probe-unique.tmp"
            collision.write_bytes(b"keep")
            with self.assertRaises(FileExistsError):
                manage.probe(self.share)
            self.assertEqual(collision.read_bytes(), b"keep")

    def test_read_failure_cleans_probe(self):
        with (
            patch.object(Path, "read_bytes", return_value=b"corrupt"),
            self.assertRaises(OSError),
        ):
            manage.probe(self.share)
        self.assertFalse(list(self.share.iterdir()))

    def test_nonwindows_no_system_changes(self):
        if os.name != "nt":
            with self.assertRaises(RuntimeError):
                manage.menu()
            self.shell.assert_not_called()


if __name__ == "__main__":
    unittest.main()
