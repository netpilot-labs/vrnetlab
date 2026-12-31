"""The tap scripts QEMU runs at each start leave rules that point at the current tap.

Run from the repo root: uv run python -m unittest discover tests
"""

import builtins
import importlib.util
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "common"))
import vrnetlab  # noqa: E402

# A tc that keeps the one kernel behaviour that matters here: a second clsact is refused, and so is a
# filter at a priority already taken; deleting the qdisc drops its filters.
FAKE_TC = r"""#!/bin/bash
[ "$1 $2" = "qdisc del" ] && { [ -e "$STATE/$4" ] || exit 2; rm "$STATE/$4"; exit; }
[ "$1 $2" = "qdisc add" ] && { [ -e "$STATE/$4" ] && exit 2; : > "$STATE/$4"; exit; }
prio=$(sed -n 's/.* prio \([0-9]*\).*/\1/p' <<< "$*")
[ -n "$prio" ] && grep -q " prio $prio " "$STATE/$4" && exit 2
echo "gen$GEN $*" >> "$STATE/$4"
"""


def load(path):
    spec = importlib.util.spec_from_file_location("launch", ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TapScripts(unittest.TestCase):
    def rules_after_restart(self, create, vm, tap, interfaces):
        """Run the script the launcher writes for two QEMU starts; return each interface's rules."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            script, state, bin_dir = tmp / "ifup", tmp / "state", tmp / "bin"
            state.mkdir()
            bin_dir.mkdir()
            (bin_dir / "tc").write_text(FAKE_TC)
            (bin_dir / "ip").write_text("#!/bin/bash\n")
            for tool in bin_dir.iterdir():
                tool.chmod(0o755)
            real_open = builtins.open
            with mock.patch("builtins.open", lambda _path, mode: real_open(script, mode)), mock.patch("os.chmod"):
                create(vm)
            env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "STATE": str(state)}
            for start in ("1", "2"):
                (state / tap).unlink(missing_ok=True)  # QEMU's exit deletes its tap
                subprocess.run(["bash", script, tap], env={**env, "GEN": start}, check=False)
            return {name: (state / name).read_text().splitlines() for name in interfaces}

    def assert_current(self, rules, counts):
        self.assertEqual({name: len(lines) for name, lines in rules.items()}, counts)
        for name, lines in rules.items():
            for line in lines:
                self.assertTrue(line.startswith("gen2 "), f"{name} keeps a rule of the first start: {line}")

    def test_data_link(self):
        vm = types.SimpleNamespace(data_intf_prefix="eth")
        rules = self.rules_after_restart(vrnetlab.VM.create_tc_tap_ifup, vm, "tap3", ("eth3", "tap3"))
        self.assert_current(rules, {"eth3": 1, "tap3": 1})

    def test_management(self):
        vm = types.SimpleNamespace(mgmt_intf="eth0", mgmt_mac="0c:00:00:00:00:01")
        rules = self.rules_after_restart(vrnetlab.VM.create_tc_tap_mgmt_ifup, vm, "tap0", ("eth0", "tap0"))
        self.assert_current(rules, {"eth0": 3, "tap0": 1})

    def test_sros_management(self):
        launch = load("nokia/sros/docker/launch.py")
        owner = next(c for c in vars(launch).values() if isinstance(c, type) and "create_tc_tap_mgmt_ifup" in vars(c))
        vm = types.SimpleNamespace(
            mgmt_mac="0c:00:00:00:00:01", mgmt_address_ipv4="172.20.20.2/24", mgmt_gw_ipv4="172.20.20.1"
        )
        rules = self.rules_after_restart(owner.create_tc_tap_mgmt_ifup, vm, "tap0", ("eth0", "tap0", "RA"))
        self.assert_current(rules, {"eth0": 3, "tap0": 3, "RA": 2})


if __name__ == "__main__":
    unittest.main()
