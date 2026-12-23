"""Unit tests for the RouterOS bootstrap (no VM, no Docker needed)."""

import importlib.util
import logging
import pathlib
import re
import sys
import types

LAUNCH_PY = pathlib.Path(__file__).resolve().parents[1] / "docker" / "launch.py"


def load_launch():
    # launch.py imports the vrnetlab common library at module level; a stub is
    # enough for the bootstrap tested here.
    stub = types.ModuleType("vrnetlab")
    stub.VM = object
    stub.VR = object
    saved = sys.modules.get("vrnetlab")
    sys.modules["vrnetlab"] = stub
    try:
        spec = importlib.util.spec_from_file_location("routeros_launch", LAUNCH_PY)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        if saved is None:
            del sys.modules["vrnetlab"]
        else:
            sys.modules["vrnetlab"] = saved
    return module


launch = load_launch()


class Router:
    """A console that echoes every line and loses the first `lost` address lines."""

    def __init__(self, lost=0):
        self.lost = lost
        self.address = False
        self.sent = []
        self.out = b""

    def write(self, cmd):
        self.sent.append(cmd)
        self.out += cmd.encode()
        if "/ip address add" in cmd:
            if self.lost:
                self.lost -= 1
            else:
                self.address = True
        elif cmd.startswith(":put"):
            self.out += b"\r\nmgmt-address-count-%d\r\n" % self.address

    def expect(self, patterns, timeout=None):
        buf, self.out = self.out, b""
        for i, pattern in enumerate(patterns):
            match = re.search(pattern.decode(), buf.decode())
            if match:
                return i, match, buf
        return -1, None, buf


def bootstrap(router, username="admin", password="admin"):
    vm = object.__new__(launch.ROS_vm)
    vm.hostname, vm.username, vm.password = "r1", username, password
    vm.logger = logging.getLogger("test")
    vm.tn = router
    vm.wait_write = lambda cmd, wait="", timeout=None: router.write(cmd)
    vm.bootstrap_config()


def sent(router, text):
    return sum(text in cmd for cmd in router.sent)


def test_address_taken_the_first_time_is_sent_once():
    router = Router()
    bootstrap(router)
    assert router.address
    assert sent(router, "/ip address add") == 1


def test_lost_address_is_sent_until_the_router_reports_it():
    router = Router(lost=2)
    bootstrap(router)
    assert router.address
    assert sent(router, "/ip address add") == 3


def test_echo_of_the_question_is_not_an_answer():
    router = Router()
    vm = object.__new__(launch.ROS_vm)
    vm.tn = router
    # the console closes the loop only on output, never on the echoed command
    vm.wait_write = lambda cmd, wait="", timeout=None: setattr(
        router, "out", cmd.encode()
    )
    assert not vm.mgmt_address_set("[admin@r1] > ")


def test_user_line():
    for username, password, line in (
        ("admin", "admin", "/user set admin password=admin"),
        ("clab", "pw", "/user add name=clab password=pw group=full"),
    ):
        router = Router()
        bootstrap(router, username, password)
        assert sent(router, line) == 1
