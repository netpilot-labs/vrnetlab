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
        try:
            client, _ = server.accept()
        except OSError:  # the test ended without a connection
            return
        with client:
            for delay, data in parts:
                time.sleep(delay)
                client.sendall(data)
            done.wait(30)

    threading.Thread(target=run, daemon=True).start()
    return server.getsockname()[1]


def scrapli_vm(test, parts):
    """The n9kv launcher's VM on scrapli, its console connected by the real start()."""
    launch = load("cisco/n9kv/docker/launch.py")
    ports = {4000: serve(test, []), 5000: serve(test, parts)}
    connect = vrnetlab.Driver.open

    def to_fake(driver):
        args = driver.transport._base_transport_args
        args.port = ports.get(args.port, args.port)
        connect(driver)

    patch = mock.patch.object(vrnetlab.Driver, "open", to_fake)
    patch.start()
    test.addCleanup(patch.stop)
    vm = booted_vm(test, launch.N9KV_vm, [], use_scrapli=True)
    vm.apply_config = lambda: None
    vm.password = "admin"
    return vm


def booted_vm(test, cls, parts, use_scrapli=False):
    """A launcher VM whose console is `parts`, connected by the real start()."""
    port = serve(test, parts)
    vm = object.__new__(cls)
    vm.__dict__.update(
        logger=logging.getLogger("test"), num=0, _smp="1", _ram=1, username="admin", qemu_args=[], uuid=None,
        fake_start_date=None, smbios=[], provision_pci_bus=False, insuffucient_nics=False,
        mgmt_passthrough=False, use_scrapli=use_scrapli, running=False, spins=0,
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
        vm.p = mock.MagicMock()
    test.addCleanup(vm.scrapli_tn.close if use_scrapli else vm.tn.close)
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


class ScrapliLaunchers(unittest.TestCase):
    def spin(self, vm):
        """One pass, in a thread: before the fix a silent console blocked it."""
        thread = threading.Thread(target=vm.bootstrap_spin, daemon=True)
        thread.start()
        thread.join(5)
        self.assertFalse(thread.is_alive(), "the console read blocks")

    def test_a_silent_console_is_counted_and_restarted(self):
        # qemu opens with telnet negotiation (IAC WILL ECHO, ...), then nothing
        for parts in ([], [(0, b"\xff\xfb\x01\xff\xfb\x03")], [(0, b"loader\r\n")]):
            with self.subTest(parts=parts):
                vm = scrapli_vm(self, parts)
                for _ in range(3):
                    self.spin(vm)
                self.assertGreaterEqual(vm.spins, 2)
                vm.spins, first = 301, vm.scrapli_tn
                with mock.patch.object(vrnetlab.subprocess, "Popen"):
                    vm.bootstrap_spin()
                self.assertEqual(vm.spins, 0)
                self.assertIsNot(vm.scrapli_tn, first)

    def test_a_prompt_whole_or_cut_by_the_read_is_found(self):
        for parts in ([(0.3, PROMPT)], [(0.3, PROMPT[:-5]), (1.2, PROMPT[-5:])]):
            with self.subTest(parts=len(parts)):
                vm = scrapli_vm(self, parts)
                for _ in range(5):
                    self.spin(vm)
                    if vm.running:
                        break
                self.assertTrue(vm.running)

    def test_a_pattern_anchored_to_the_start_of_a_read_is_found(self):
        vm = scrapli_vm(self, [(0, b"some boot text\r\n"), (0.4, b"A:sr1# ")])
        idx, match, text = vm.con_expect([b"^[^ ]+#"], 2)
        self.assertEqual((idx, match.group(), text), (0, b"A:sr1#", b"some boot text\nA:sr1# "))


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
