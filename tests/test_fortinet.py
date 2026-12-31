"""The Fortinet launchers against a scripted console. Run from the repo root: python3 -m unittest tests/test_fortinet.py"""

import importlib.util
import os
import pathlib
import re
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
FORTINET = ROOT / "fortinet"
CA_CERT = FORTINET / "lab-fgfm/lab-ca.crt"
CA_KEY = FORTINET / "lab-fgfm/lab-ca.key"
sys.path[:0] = [str(ROOT / "common"), str(FORTINET / "lab-fgfm"), str(FORTINET / "fortimanager/docker")]
import adom_ca  # noqa: E402
import lab_fgfm  # noqa: E402


def load(name):
    spec = importlib.util.spec_from_file_location(f"{name}_launch", FORTINET / name / "docker/launch.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # the launchers reap every child themselves, which would lose the exit codes read here
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    return module


fmg = load("fortimanager")
fgt = load("fortigate")


class FakeConsole:
    """Answers each line with the reply of the first pattern it matches, else with the prompt."""

    def __init__(self, replies, prompt="lab # "):
        self.replies, self.prompt = replies, prompt
        self.sent, self.buf, self.unmatched = [], b"", b""

    def write(self, data):
        for line in data.decode().split("\r")[:-1] or [data.decode()]:
            self.sent.append(line)
            reply = next((r for p, r in self.replies if re.search(p, line)), f"\r\n{self.prompt}")
            if isinstance(reply, list):
                reply = reply.pop(0) if len(reply) > 1 else reply[0]
            self.buf += line.encode() + reply.encode()

    def expect(self, patterns, timeout=None):
        for i, p in enumerate(patterns):
            m = re.search(p, self.buf)
            if m:
                res, self.buf = self.buf[: m.end()], self.buf[m.end() :]
                return i, m, res
        res, self.buf = self.buf, b""
        return -1, None, res

    def read_very_eager(self):
        res, self.buf = self.buf, b""
        return res

    def close(self):
        pass


class Certificate(unittest.TestCase):
    def test_names_the_serial_and_is_signed_by_the_lab_ca(self):
        key, cert = lab_fgfm.issue("FGVMEV0123456789", str(CA_CERT), str(CA_KEY))
        self.assertTrue(key.startswith("-----BEGIN RSA PRIVATE KEY-----"))
        with tempfile.NamedTemporaryFile("w", suffix=".crt") as f:
            f.write(cert + "\n")
            f.flush()
            out = subprocess.run(
                ["openssl", "x509", "-noout", "-subject", "-in", f.name], capture_output=True, text=True
            ).stdout
            self.assertRegex(out, r"CN ?= ?FGVMEV0123456789")
            subprocess.run(["openssl", "verify", "-CAfile", str(CA_CERT), f.name], check=True, capture_output=True)


class Announcement(unittest.TestCase):
    def test_only_a_fortimanager_of_the_same_lab_counts(self):
        with mock.patch.dict(os.environ, {"CLAB_LABEL_CONTAINERLAB": "a"}):
            mine = lab_fgfm.announcement()
            with mock.patch.dict(os.environ, {"CLAB_LABEL_CONTAINERLAB": "ab"}):
                other = lab_fgfm.announcement()
            sock = mock.MagicMock()
            sock.__enter__.return_value = sock
            sock.recv.side_effect = [other, b"noise", mine]
            heard = threading.Event()
            with mock.patch.object(lab_fgfm.socket, "socket", return_value=sock):
                lab_fgfm._listen(heard)
        self.assertTrue(heard.is_set())
        self.assertEqual(sock.recv.call_count, 3)


class FortiGate(unittest.TestCase):
    def vm(self, serial="FGVMEV0123456789", heard=True, replies=()):
        vm = object.__new__(fgt.FortiOS_vm)
        vm.logger = mock.MagicMock()
        vm.num, vm.username, vm.password = 0, "admin", "pw"
        vm.fgfm_ready, vm.fgfm_next_try = False, 0
        vm.lab_has_fortimanager = threading.Event()
        if heard:
            vm.lab_has_fortimanager.set()
        self.console = FakeConsole([*replies, ("get system status", f"\r\nSerial-Number: {serial}\r\nlab # ")])
        return vm

    def work(self, vm):
        issue = lambda sn: (f"KEY {sn}", f"CERT {sn}")  # noqa: E731
        with mock.patch.object(fgt.vrnetlab, "Console", return_value=self.console) as opened:
            with mock.patch.object(fgt.lab_fgfm, "issue", issue):
                vm.work_fgfm()
        return opened

    def test_without_a_fortimanager_the_console_is_not_touched(self):
        self.work(self.vm(heard=False)).assert_not_called()

    def test_an_evaluation_fortigate_gets_a_certificate_once(self):
        vm = self.vm()
        self.work(vm)
        self.assertIn('set certificate "CERT FGVMEV0123456789"', self.console.sent)
        self.assertIn("set local-cert fgfm", self.console.sent)
        self.assertIn("append allowaccess fgfm", self.console.sent)
        self.work(vm).assert_not_called()

    def test_a_licensed_fortigate_keeps_its_own_certificate(self):
        self.work(self.vm(serial="FGVM02TM00000000"))
        self.assertIn("append allowaccess fgfm", self.console.sent)
        self.assertNotIn("set local-cert fgfm", self.console.sent)

    def test_a_refused_login_is_not_repeated_at_once(self):
        vm = self.vm(replies=[("^$", "\r\nlab login: "), ("^admin$", "\r\nPassword: "), ("^pw$", "\r\nlab login: ")])
        self.work(vm)
        self.assertFalse(vm.fgfm_ready)
        self.assertLessEqual(self.console.sent.count("pw"), 2)
        self.work(vm).assert_not_called()


class FortiGateConsole(FakeConsole):
    """A FortiGate with `password`; it asks for a new one when the password is empty."""

    def __init__(self, password, hostname):
        self.password, self.hostname = password, hostname
        self.state, self.sent, self.buf = "login", [], f"\r\n{hostname} login: ".encode()

    def write(self, data):
        for line in data.decode().split("\r")[:-1]:
            self.sent.append(line)
            self.buf += line.encode() + self.answer(line).encode()

    def answer(self, line):
        login, cli = f"\r\n{self.hostname} login: ", f"\r\nWelcome!\r\n\r\n{self.hostname} # "
        if self.state == "login" and line:
            self.state = "password"
            return "\r\nPassword: "
        if self.state == "password":
            if line != self.password:
                self.state = "login"
                return "\r\nLogin incorrect\r\n" + login
            self.state = "cli" if line else "new"
            return cli if line else "\r\nYou are forced to change your password.\r\nNew Password:"
        if self.state == "new":
            self.password, self.state = line, "confirm"
            return "\r\nConfirm Password:"
        if self.state == "confirm":
            self.state = "cli"
            return cli
        return login if self.state == "login" else f"\r\n{self.hostname} # "

    def read_until(self, _text):
        return self.read_very_eager()


class FortiGateBoot(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name in ("PASSWORD_SET", "CONFIGURED", "LOG_DISK", "STARTUP_CONFIG_FILE"):
            self.patch(fgt, name, str(pathlib.Path(self.dir.name, name)))
        self.patch(fgt.time, "sleep", mock.Mock())
        pathlib.Path(fgt.STARTUP_CONFIG_FILE).write_text("config system dns\nend\n")

    def patch(self, obj, name, value):
        patch = mock.patch.object(obj, name, value)
        patch.start()
        self.addCleanup(patch.stop)

    def boot(self, console):
        """One start of the container, until the node is running."""
        def init(vm, username, password, **_kwargs):
            vm.__dict__.update(username=username, password=password, use_scrapli=False, qemu_args=[], num=0)
            vm.logger, vm.start_time, vm.qm = mock.MagicMock(), fgt.datetime.datetime.now(), None
            vm.mgmt_tcp_ports = []

        def run(cmd, **_kwargs):
            self.disks_created.append(cmd[-2])
            pathlib.Path(cmd[-2]).touch()

        self.disks_created = []
        with mock.patch.object(fgt.vrnetlab.VM, "__init__", init), mock.patch.object(
            fgt.vrnetlab, "run_command", run
        ), mock.patch.object(fgt.vrnetlab, "find_disk_image", return_value="/fortios-v7.qcow2"), mock.patch.object(
            fgt.lab_fgfm, "listen", threading.Event
        ):
            vm = fgt.FortiOS_vm("fw1", "admin", "New!12345", "tc")
        vm.tn = console
        for _ in range(60):
            vm.bootstrap_spin()
            if vm.running:
                return vm
        self.fail(f"never running, sent {console.sent}")

    def test_the_first_boot_sets_the_password_and_applies_the_startup_config(self):
        console = FortiGateConsole("", "FortiGate-VM64-KVM")
        self.boot(console)
        self.assertEqual(console.sent[:4], ["admin", "", "New!12345", "New!12345"])
        self.assertIn("set hostname fw1", console.sent)
        self.assertIn("config system dns", console.sent)
        self.assertEqual(self.disks_created, [fgt.LOG_DISK])

    def test_a_restart_logs_in_with_the_password_and_changes_nothing(self):
        self.boot(FortiGateConsole("", "FortiGate-VM64-KVM"))
        console = FortiGateConsole("New!12345", "renamed-by-the-user")
        self.boot(console)
        self.assertEqual(console.sent, ["admin", "New!12345"])
        self.assertEqual(self.disks_created, [])

    def test_a_restart_after_the_user_changed_the_password_ends_running(self):
        self.boot(FortiGateConsole("", "FortiGate-VM64-KVM"))
        console = FortiGateConsole("Users!Own1", "fw1")
        vm = self.boot(console)
        self.assertEqual(console.sent.count("New!12345"), fgt.MAX_REFUSED_LOGINS)
        vm.logger.warning.assert_called_once()


class FortiManager(unittest.TestCase):
    def vm(self, replies, prompt="fmg # "):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.marker = pathlib.Path(self.dir.name, "password.set")
        for name, value in (("PASSWORD_SET", str(self.marker)), ("STARTUP_CONFIG_TRIED", f"{self.dir.name}/tried")):
            patch = mock.patch.object(fmg, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        vm = object.__new__(fmg.FortiManager_vm)
        vm.logger, vm.password, vm.failed_logins = mock.MagicMock(), "New!12345", 0
        vm.tn = FakeConsole(replies, prompt)
        return vm

    def test_first_login_changes_the_password(self):
        vm = self.vm(
            [
                ("^admin$", "\r\nPassword: "),
                ("^$", "\r\nYou are forced to change your password!\r\n\r\nNew Password:"),
                ("^New!", ["****\r\nRe-enter New Password:", "****\r\nFMG-VM64-KVM # "]),
            ]
        )
        self.assertTrue(vm.login())
        self.assertEqual(vm.tn.sent, ["admin", "", "New!12345", "New!12345"])

    def test_login_after_a_restart_uses_the_password(self):
        vm = self.vm([("^admin$", "\r\nPassword: ")])
        self.marker.touch()
        self.assertTrue(vm.login())
        self.assertEqual(vm.tn.sent, ["admin", "New!12345"])

    def test_a_login_refused_too_early_is_tried_again(self):
        vm = self.vm([("^admin$", "\r\nPassword: "), ("^$", "\r\nLogin incorrect\r\n\r\nFMG login: ")])
        self.assertFalse(vm.login())
        with mock.patch.object(fmg.time, "sleep"):
            self.assertTrue(vm.retry_login())

    def test_only_refused_lines_are_reported_and_a_logout_is_survived(self):
        replies = [
            ("^config", "\r\n(global)# "),
            ("nonsense", "\r\ncommand parse error before 'nonsense'\r\n(global)# "),
            ("^set ok", "\r\n(global)# "),
            ('^set ca "l1$', "\r\n> "),
            ("^end", ["\r\nThe session is expired.\r\n\r\nfmg login: ", "\r\nfmg # "]),
            ("^admin$", "\r\nPassword: "),
        ]
        vm = self.vm(replies)
        self.marker.touch()
        cmds = ["config system global", "set nonsense 5", "set ok 1", 'set ca "l1\nl2"', "end", "end"]
        self.assertEqual(vm.run(cmds), [("set nonsense 5", "command parse error before 'nonsense'")])
        self.assertIn("New!12345", vm.tn.sent)

    def test_the_management_routes_come_after_every_route_of_the_user(self):
        vm = self.vm([])
        vm.hostname, vm.mgmt_address_ipv4, vm.mgmt_gw_ipv4 = "fm", "172.20.20.3/24", "172.20.20.1"
        cmds = vm.platform_config()
        routes = cmds[cmds.index("config system route") + 1 :]
        routes = routes[: routes.index("end")]
        self.assertEqual([r for r in routes if r.startswith("edit")], ["edit 65535", "edit 65534"])
        # the API client is reached through port1 whatever the user's default route is
        self.assertIn(f"set dst {fmg.API_CLIENT}/32", routes[routes.index("edit 65534") :])

    def test_a_restarted_qemu_gets_a_new_api_path_and_watch(self):
        vm, old = self.vm([]), mock.Mock()
        vm.password, vm.mgmt_address_ipv4, vm.adom_ca_watch = "x", "192.0.2.9/24", old
        vm.open_api_path = mock.Mock(return_value=True)
        with mock.patch.object(fmg.subprocess, "run", return_value=mock.Mock(returncode=0)), mock.patch.object(
            fmg.subprocess, "Popen"
        ) as popen:
            vm.remove_adom_ca()
        old.terminate.assert_called_once()
        vm.open_api_path.assert_called_once()
        self.assertIs(vm.adom_ca_watch, popen.return_value)


class AdomCa(unittest.TestCase):
    def test_removes_the_ca_of_fortigate_adoms_and_looks_again(self):
        cas, deleted = {"root", "lab"}, []

        def api(method, url):
            if url == "/dvmdb/adom":
                return 0, [
                    {"name": "root", "oid": 3, "restricted_prds": "fos"},
                    {"name": "lab", "oid": 9, "restricted_prds": "fos"},
                    {"name": "FortiMail", "oid": 4, "restricted_prds": "fml"},
                ]
            adom = url.split("/")[4]
            self.assertTrue(url.endswith(f"/{adom}_CA3"))
            if method == "delete":
                cas.discard(adom)
                deleted.append(adom)
            return (0 if adom in cas or method == "delete" else -3), None

        done = set()
        adom_ca.clean(api, done)
        self.assertEqual((deleted, done), (["root", "lab"], set()))
        adom_ca.clean(api, done)
        self.assertEqual((deleted, done), (["root", "lab"], {3, 9}))


class ConfigFile(unittest.TestCase):
    def test_comments_are_dropped_and_a_value_over_lines_is_one_command(self):
        text = '#conf\n\nset old-password ENC a+b=\nconfig x\n    set a "one \\" quote"\n    set b "l1\n  # l2\nl3"\nend\n'
        self.assertEqual(
            fmg.commands(text), ["config x", 'set a "one \\" quote"', 'set b "l1\n  # l2\nl3"', "end"]
        )


if __name__ == "__main__":
    unittest.main()
