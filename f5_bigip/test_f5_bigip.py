"""python3 -m unittest f5_bigip/test_f5_bigip.py  (no image, no device: tmsh and the console are faked)"""

import importlib.util
import logging
import os
import re
import signal
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

DOCKER = Path(__file__).resolve().parent / "docker"
sys.modules.setdefault("vrnetlab", types.SimpleNamespace(VM=object, VR=object))
spec = importlib.util.spec_from_file_location("f5_launch", DOCKER / "launch.py")
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)
# launch.py reaps every child itself, which would turn each exit code read here into 0
signal.signal(signal.SIGCHLD, signal.SIG_DFL)

# prints config for list, fails or succeeds on load as told, records every call
FAKE_TMSH = """#!/bin/bash
echo "$*" >> "$STATE/calls"
case "$*" in
  "-q list sys management-ip one-line") cat "$STATE/ips" ;;
  "-q list "*) [ -z "$LIST_FAILS" ] && echo "saved: $*" ;;
  *"file "*access.scf) cp "$STATE/access.scf" "$STATE/merged-back" ;;
  *"file "*startup-config.cfg) echo "sys management-ip 9.9.9.9/24 { }" >> "$STATE/ips"; echo "$LOAD_OUT"; exit ${LOAD_RC:-0} ;;
esac
"""


class ApplyScript(unittest.TestCase):
    def run_script(self, **env):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.dir)])
        (self.dir / "startup-config.cfg").write_text("net vlan v10 { }\n")
        (self.dir / "ips").write_text("sys management-ip 172.20.20.3/24 { }\n")
        (self.dir / "tmsh").write_text(FAKE_TMSH)
        (self.dir / "calls").touch()
        (self.dir / "getent").write_text("#!/bin/bash\necho \"root:$ROOT_HASH:20000::::::\"\n")
        for tool in ("tmsh", "getent"):
            (self.dir / tool).chmod(0o755)
        res = subprocess.run(
            ["bash", str(DOCKER / "apply-startup-config.sh")],
            env={"PATH": f"{self.dir}:/usr/bin:/bin", "STATE": str(self.dir), "STARTUP_DIR": str(self.dir), "ROOT_HASH": "$6$ab$cd", **env},
            capture_output=True,
            text=True,
        )
        self.calls = (self.dir / "calls").read_text().splitlines()
        return res

    def assert_access_restored(self):
        merges = [c.rsplit("/", 1)[1] for c in self.calls if "merge file" in c]
        self.assertEqual(merges, ["startup-config.cfg", "access.scf"])
        self.assertIn("-q delete sys management-ip 9.9.9.9/24", self.calls)
        self.assertNotIn("-q delete sys management-ip 172.20.20.3/24", self.calls)
        self.assertEqual(self.calls[-1], "-q save sys config")
        back = (self.dir / "merged-back").read_text()
        self.assertIn('auth user root {\n    encrypted-password "$6$ab$cd"\n}', back)
        self.assertIn("saved: -q list auth user admin", back)
        self.assertFalse((self.dir / "access.scf").exists())

    def test_applied(self):
        self.assertEqual(self.run_script().returncode, 0)
        self.assert_access_restored()

    def test_device_error_is_reported_and_access_restored(self):
        msg = "01070356:3: Load balancing feature not licensed."
        for rc in ("1", "0"):
            res = self.run_script(LOAD_OUT=msg, LOAD_RC=rc)
            self.assertEqual(res.returncode, 1)
            self.assertIn(msg, res.stdout)
            self.assert_access_restored()

    def test_warning_is_not_a_failure(self):
        self.assertEqual(self.run_script(LOAD_OUT="01071859:4: Warning generated").returncode, 0)

    def test_nothing_is_merged_when_access_cannot_be_saved(self):
        for env in ({"LIST_FAILS": "1"}, {"ROOT_HASH": ""}):
            self.assertEqual(self.run_script(**env).returncode, 3)
            self.assertFalse([c for c in self.calls if "merge" in c])


class Identity(unittest.TestCase):
    def of(self, lab, node):
        with patch.dict(os.environ, {"CLAB_LABEL_CONTAINERLAB": lab, "CLAB_LABEL_CLAB_NODE_NAME": node}):
            return launch.node_identity()

    def test_fixed_per_lab_and_node(self):
        self.assertEqual(self.of("a", "lb1"), self.of("a", "lb1"))
        self.assertEqual(len({self.of("a", "lb1"), self.of("a", "lb2"), self.of("b", "lb1")}), 3)
        self.assertRegex(self.of("a", "lb1")[1], r"^0c:00(:[0-9a-f]{2}){4}$")

    def test_none_outside_containerlab(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(launch.node_identity())


class Console:
    """Echoes the command like a tty (twice, as BIG-IP's does), then prints each queued (rc, output)."""

    def __init__(self, *results):
        self.results, self.sent, self.buf = list(results), [], ""

    def write(self, data):
        self.sent.append(data.decode())
        rc, out = self.results.pop(0)
        self.buf = f"{data.decode()}\r[root@bigip] # {data.decode()}\r##OUT:\r\n{out}\r\n##RC:{rc}:\r\n[root@bigip] # "

    def expect(self, patterns, timeout=None):
        m = re.search(patterns[0].decode(), self.buf)
        return (0, m, self.buf.encode()) if m else (-1, None, self.buf.encode())


class LoginConsole:
    """A restarted device: root's password is no longer the factory one. Like login(1), an empty
    line after a failed login is taken as a user name."""

    def __init__(self, password):
        self.password, self.state, self.user, self.failed = password, "login", None, False
        self.buf, self.commands = "", []

    def write(self, data):
        line = data.decode().rstrip("\n")
        if self.state == "login" and not line and not self.failed:
            self.buf += "localhost login: "
        elif self.state == "login":
            self.user, self.state = line, "password"
            self.buf += "Password: "
        elif self.state == "password" and (self.user, line) == ("root", self.password):
            self.state = "shell"
            self.buf += "Last failed login: Thu Dec 31 09:31:53 PST 2026 on ttyS0\r\n"
            self.buf += "Last login: Thu Dec 31 09:16:43 PST 2026 on ttyS0\r\n[root@localhost] config # "
        elif self.state == "password":
            self.state, self.failed = "login", True
            self.buf += "\r\nLogin incorrect\r\n\r\nlocalhost login: "
        else:
            self.commands.append(line)
            self.buf += "running\r\n[root@localhost] config # "

    def expect(self, patterns, timeout=None):
        found = [(m.start(), i, m) for i, p in enumerate(patterns) if (m := re.search(p.decode(), self.buf))]
        if not found:
            return -1, None, self.buf.encode()
        _, i, m = min(found, key=lambda f: f[:2])
        out, self.buf = self.buf[: m.end()], self.buf[m.end() :]
        return i, m, out.encode()


class ConsoleLogin(unittest.TestCase):
    def test_restart_logs_in_with_the_changed_password(self):
        vm = object.__new__(launch.F5BigIPVM)
        vm.tn, vm.logger, vm.console_provisioned = LoginConsole("Labl@b!234"), logging.getLogger("t"), False
        vm.mgmt_address_ipv4, vm.mgmt_gw_ipv4 = "172.20.20.2/24", "172.20.20.1"
        vm.admin_password, vm.root_password = "Labl@b!234", "default"
        with self.assertLogs("t", "INFO"):
            vm.configure_mgmt_via_console()
        self.assertTrue(vm.console_provisioned)
        self.assertIn("tmsh -c 'modify auth user admin password Labl@b!234 shell tmsh'", vm.tn.commands)


class ApplyFromLauncher(unittest.TestCase):
    def vm(self, console, provisioned=True):
        vm = object.__new__(launch.F5BigIPVM)
        vm.tn, vm.logger = console, logging.getLogger("t")
        vm.has_startup_config, vm.console_provisioned = True, provisioned
        marker = tempfile.mktemp()
        p = patch.object(launch, "STARTUP_CONFIG_MARKER", marker)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(lambda: os.path.exists(marker) and os.remove(marker))
        return vm

    def test_device_error_reaches_the_log_and_restart_does_not_retry(self):
        con = Console((0, ""), (1, "01070356:3: Load balancing feature not licensed."))
        vm = self.vm(con)
        with self.assertLogs("t", "ERROR") as logs:
            vm.apply_startup_config()
        self.assertTrue(logs.output[0].endswith("(code 1): 01070356:3: Load balancing feature not licensed."))
        vm.apply_startup_config()
        self.assertEqual(len(con.sent), 2)

    def test_copy_failure_is_tried_again_on_the_next_boot(self):
        vm = self.vm(Console((32, "mount: failed"), (0, ""), (0, "")))
        with self.assertLogs("t", "ERROR"):
            vm.apply_startup_config()
        with self.assertLogs("t", "INFO") as logs:
            vm.apply_startup_config()
        self.assertIn("Startup config applied", logs.output[-1])

    def test_not_run_without_management(self):
        con = Console()
        with self.assertLogs("t", "ERROR"):
            self.vm(con, provisioned=False).apply_startup_config()
        self.assertEqual(con.sent, [])


if __name__ == "__main__":
    unittest.main()
