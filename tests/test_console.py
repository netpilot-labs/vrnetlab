"""The console and restart behaviour every launcher gets from common/vrnetlab.py.

Run from the repo root: uv run python -m unittest discover tests
"""

import importlib.util
import logging
import pathlib
import socket
import sys
import threading
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "common"))
import vrnetlab  # noqa: E402

PROMPT = b"\r\nDebian GNU/Linux 11 OS10 ttyS0\r\n\r\nOS10 login: "
BANNER = b"\r\nFreeBSD/amd64 (Amnesiac) (ttyu0)\r\n\r\nlogin: "


def load(path):
    spec = importlib.util.spec_from_file_location("launch", ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def serve(test, parts):
    """A console that sends each (delay, bytes) part; returns its port."""
    server = socket.create_server(("127.0.0.1", 0))
    done = threading.Event()
    test.addCleanup(server.close)
    test.addCleanup(done.set)

    def run():
        client, _ = server.accept()
        with client:
            for delay, data in parts:
                time.sleep(delay)
                client.sendall(data)
            done.wait(30)

    threading.Thread(target=run, daemon=True).start()
    return server.getsockname()[1]


def booted_vm(test, cls, parts):
    """A launcher VM whose console is `parts`, connected by the real start()."""
    port = serve(test, parts)
    vm = object.__new__(cls)
    vm.__dict__.update(
        logger=logging.getLogger("test"), num=0, _smp="1", _ram=1, username="admin", qemu_args=[], uuid=None,
        fake_start_date=None, smbios=[], provision_pci_bus=False, insuffucient_nics=False,
        mgmt_passthrough=False, use_scrapli=False, running=False, spins=0,
        credentials=[["admin", "admin"]], banner_seen=False, console_since_banner=b"",
        amnesiac_retried=False,
    )
    vm.gen_mgmt = vm.gen_nics = lambda: []
    vm.wait_write = lambda *a, **k: None
    vm.bootstrap_config = vm.startup_config = lambda: None

    # 4000 is the qemu monitor, 5000 the serial console
    def connect(address, *a, **k):
        if address[1] == 4000:
            return mock.MagicMock()
        s = socket.socket()
        s.connect(("127.0.0.1", port))
        return s

    with mock.patch.object(vrnetlab.subprocess, "Popen"), mock.patch.object(
        vrnetlab.telnetlib.socket, "create_connection", connect
    ):
        vm.start()
    test.addCleanup(vm.tn.close)
    return vm


class Launchers(unittest.TestCase):
    def test_a_prompt_cut_by_the_one_second_read_is_found(self):
        for path, cls in (("dell/ftosv", "FTOS_vm"), ("sonic", "SONiC_vm")):
            launch = load(f"{path}/docker/launch.py")
            for parts in ([(0.3, PROMPT)], [(0.3, PROMPT[:-5]), (1.2, PROMPT[-5:])]):
                with self.subTest(path, parts=len(parts)):
                    vm = booted_vm(self, getattr(launch, cls), parts)
                    for _ in range(5):
                        vm.bootstrap_spin()
                        if vm.running:
                            break
                    self.assertTrue(vm.running)

    def test_vjunos_reads_the_amnesiac_banner_cut_in_two(self):
        for name in ("router", "switch"):
            with self.subTest(name):
                launch = load(f"juniper/vjunos{name}/docker/launch.py")
                vm = booted_vm(
                    self, getattr(launch, f"VJUNOS{name.upper()}_vm"),
                    [(0.3, BANNER[:13]), (1.2, BANNER[13:])],
                )
                vm.retry_fresh_boot = mock.Mock()
                for _ in range(5):
                    vm.bootstrap_spin()
                    if vm.retry_fresh_boot.called or vm.running:
                        break
                vm.retry_fresh_boot.assert_called_once()

    def test_a_boot_after_a_give_up_gets_its_full_time(self):
        launch = load("dell/ftosv/docker/launch.py")
        vm = booted_vm(self, launch.FTOS_vm, [])
        vm.spins = 301
        with mock.patch.object(vrnetlab.subprocess, "Popen"), mock.patch.object(
            vrnetlab.telnetlib.socket, "create_connection", return_value=mock.MagicMock()
        ):
            vm.p = mock.MagicMock()
            vm.bootstrap_spin()
        self.assertEqual(vm.spins, 0)


class ConsoleExpect(unittest.TestCase):
    def test_reads(self):
        console = vrnetlab.Console(
            "127.0.0.1", serve(self, [(0, b"old login: x\r\nlog"), (0.6, b"in: rest#")])
        )
        self.addCleanup(console.close)
        self.assertEqual(console.expect([b"nothing"], 0.3)[2], b"old login: x\r\nlog")
        # a silent read is empty, and a prompt an earlier read held is not matched again
        self.assertEqual(console.expect([b"login:"], 0.1), (-1, None, b""))
        idx, match, text = console.expect([b"never", b"login:"], 0.6)
        self.assertEqual((idx, match.group(), text), (1, b"login:", b"in:"))
        # what followed the prompt is still there to read
        self.assertEqual(console.read_until(b"#", 1), b" rest#")


if __name__ == "__main__":
    unittest.main()
