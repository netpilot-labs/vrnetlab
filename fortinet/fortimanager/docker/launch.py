#!/usr/bin/env python3

import argparse
import datetime
import ipaddress
import logging
import os
import re
import signal
import subprocess
import sys
import time

import lab_fgfm
import vrnetlab

# containerlab binds <lab dir>/<node>/config to /config
STARTUP_CONFIG_FILE = "/config/startup-config.cfg"
# not .qcow2: find_disk_image would take it for the system disk after a restart
DATA_DISK = "/data.img"
# both are written for this disk and gone with the container on a redeploy
PASSWORD_SET = "/password.set"
STARTUP_CONFIG_TRIED = "/startup-config.tried"
DEFAULT_PASSWORD = "Fortinet!1234"
LAB_CA = "NetPilotLabCA"
API_NETNS = "fmgapi"
API_CLIENT = "192.0.2.2"
# A route's number is also its priority, the lowest wins. Last, so that they never take a number a user's
# config uses and a user's default route wins over the one of port1; the API client keeps its own way back.
MGMT_ROUTE = 65535
API_ROUTE = 65534


def handle_SIGCHLD(_signal, _frame):
    os.waitpid(-1, os.WNOHANG)


def handle_SIGTERM(_signal, _frame):
    sys.exit(0)


signal.signal(signal.SIGINT, handle_SIGTERM)
signal.signal(signal.SIGTERM, handle_SIGTERM)
signal.signal(signal.SIGCHLD, handle_SIGCHLD)

TRACE_LEVEL_NUM = 9
logging.addLevelName(TRACE_LEVEL_NUM, "TRACE")


def trace(self, message, *args, **kws):
    if self.isEnabledFor(TRACE_LEVEL_NUM):
        self._log(TRACE_LEVEL_NUM, message, args, **kws)


logging.Logger.trace = trace

PROMPT = rb"(?m)^\r?(?:[\w.-]+ |\([^)\r\n]+\) ?)# $"  # "name # ", "(context)# "
MORE_INPUT = rb"(?m)^\r?> $"  # inside a quoted value that spans lines
# "Re-enter New Password:" ends in it too
NEW_PASSWORD = rb"New Password: ?"
PASSWORD = rb"(?<!New )Password: ?"
LOGIN = rb"(?<!Last )login: "
CONFIRM = rb"\(y/n\)"

REJECTED = re.compile(
    r"command parse error|Return code -?\d|Unknown action|ambiguous command|incomplete command"
    r"|not found|invalid|no object in the end|fail",
    re.I,
)


def commands(text):
    """The commands of a config file: comments and empty lines dropped, a quoted value that spans lines kept whole.
    "set old-password" too: FortiManager prints it in a saved config and refuses it."""
    res, pending = [], None
    for line in text.splitlines():
        if pending is None and (not line.strip() or line.lstrip().startswith("#")):
            continue
        if pending is None and line.split()[:2] == ["set", "old-password"]:
            continue
        cmd = line.strip() if pending is None else f"{pending}\n{line}"
        if len(re.findall(r'(?<!\\)"', cmd)) % 2:
            pending = cmd
        else:
            res.append(cmd)
            pending = None
    return res + ([pending] if pending else [])


def valid_password(password):
    """FortiManager's policy: 8 characters, upper and lower case, a digit and a special character."""
    return len(password) >= 8 and all(re.search(c, password) for c in ("[A-Z]", "[a-z]", "[0-9]", "[^A-Za-z0-9]"))


class FortiManager_vm(vrnetlab.VM):
    def __init__(self, hostname, username, password, conn_mode):
        super().__init__(
            username,
            password,
            disk_image=vrnetlab.find_disk_image("/"),
            ram=8192,
            smp="4",
            driveif="virtio",
            provision_pci_bus=False,
            mgmt_passthrough=True,
        )
        self.conn_mode = conn_mode
        self.hostname = hostname
        self.num_nics = 11  # port2 to port12
        self.nic_type = "virtio-net-pci"
        self.failed_logins = 0
        self.adom_ca_watch = None

        if not os.path.exists(DATA_DISK):
            vrnetlab.run_command(["qemu-img", "create", "-f", "qcow2", DATA_DISK, "100G"])
        self.qemu_args.extend(["-drive", f"if=virtio,format=qcow2,file={DATA_DISK},index=1"])

    def bootstrap_spin(self):
        if self.spins > 300:
            self.logger.warning("no output from serial console, restarting VM")
            self.stop()
            self.start()
            return

        idx, _, res = self.tn.expect([LOGIN], 1)
        if idx == 0:
            if self.login():
                self.provision()
                self.remove_adom_ca()
            elif self.retry_login():
                return
            self.running = True
            self.tn.close()
            self.logger.info(f"Startup complete in {datetime.datetime.now() - self.start_time}")
            return

        if res:
            self.logger.trace(f"OUTPUT: {res.decode(errors='replace')}")
            self.spins = 0
        self.spins += 1

    def expect(self, patterns, timeout=60):
        idx, _, res = self.tn.expect(patterns, timeout)
        out = res.decode(errors="replace").replace("\r", "")
        self.logger.trace(f"CONSOLE: {out}")
        return idx, out

    def login(self):
        """From a login prompt to the CLI, through the password change of the first boot."""
        self.tn.write(b"admin\r")
        for _ in range(6):
            idx, _ = self.expect([PROMPT, NEW_PASSWORD, PASSWORD, LOGIN])
            if idx == 0:
                return True
            if idx == 1:
                self.tn.write(self.password.encode() + b"\r")
                with open(PASSWORD_SET, "a"):
                    pass
            elif idx == 2:
                self.tn.write((self.password if os.path.exists(PASSWORD_SET) else "").encode() + b"\r")
            else:
                break
        return False

    def retry_login(self):
        """The login prompt shows before FortiManager accepts a login, so a refused one is tried again.
        Slowly: it locks the console for a minute after three."""
        self.failed_logins += 1
        if self.failed_logins > 5 and os.path.exists(PASSWORD_SET):
            self.logger.error("NOT CONFIGURED: the console refused the admin login (was its password changed?)")
            return False
        self.logger.info("Login refused, trying again in 20 seconds")
        time.sleep(20)
        self.tn.read_very_eager()
        self.tn.write(b"\r")
        return True

    def cli(self, cmd):
        """Run one command, return what the console printed after its echo."""
        out = ""
        lines = cmd.split("\n")
        for i, line in enumerate(lines):
            self.tn.write(line.encode() + b"\r")
            wait = [PROMPT, CONFIRM, LOGIN] if i == len(lines) - 1 else [MORE_INPUT]
            idx, res = self.expect(wait)
            out += res
        while idx == 1:
            self.tn.write(b"y")
            idx, res = self.expect(wait)
            out += res
        if idx == 2:
            # a change to the admin user ends its sessions, this one included
            self.logger.debug(f"logged out after {lines[0]!r}, logging in again")
            self.login()
        return out[len(cmd) :]

    def run(self, cmds):
        """Run the commands, return the refused ones as (command, answer)."""
        refused = []
        for cmd in cmds:
            out = self.cli(cmd)
            if REJECTED.search(out):
                refused.append((cmd.split("\n")[0], " | ".join(s.strip() for s in out.splitlines()[:-1] if s.strip())))
        return refused

    def provision(self):
        # once per disk: after a restart the disk holds it, and what the user changed since
        if not os.path.exists(STARTUP_CONFIG_TRIED):
            with open(STARTUP_CONFIG_TRIED, "a"):
                pass
            # a saved config names the CA before it defines it, and the block that does is refused whole
            self.run(self.lab_ca_config())
            self.startup_config()
        # after the startup config: a saved one carries the address of the lab it was saved in
        for cmd, out in self.run(self.lab_ca_config() + self.platform_config()):
            self.logger.error(f"FortiManager REFUSED {cmd!r}: {out}")

    def lab_ca_config(self):
        with open(lab_fgfm.CA_CERT) as f:
            return ["config system certificate ca", f"edit {LAB_CA}", f'set ca "{f.read().strip()}"', "end"]

    def platform_config(self):
        address = ipaddress.ip_interface(self.mgmt_address_ipv4)
        return [
            "config system interface",
            "edit port1",
            "set mode static",
            f"set ip {address.ip} {address.netmask}",
            "set allowaccess ping https ssh http",
            "end",
            "config system route",
            f"edit {MGMT_ROUTE}",
            "set device port1",
            f"set gateway {self.mgmt_gw_ipv4}",
            "next",
            f"edit {API_ROUTE}",
            f"set dst {API_CLIENT}/32",
            "set device port1",
            f"set gateway {self.mgmt_gw_ipv4}",
            "end",
            "config system global",
            f"set hostname {self.hostname}",
            "set fgfm-allow-vm enable",
            f"set fgfm-ca-cert {LAB_CA}",
            "end",
            # An evaluation FortiGate lacks settings that FortiManager compares after an install. "optimal"
            # fails an install only on a command the device refused.
            "config system dm",
            "set verify-install optimal",
            "end",
            # last: it ends the session
            "config system admin user",
            "edit admin",
            "set rpc-permit read-write",
            "end",
        ]

    def open_api_path(self):
        """A network namespace that reaches FortiManager's address.

        The container has that address itself (transparent management), so a connection from here would stay
        here. The namespace talks to the VM's tap directly, from a documentation address (RFC 5737). The VM
        answers through its gateway, so the namespace end has the gateway's MAC address.
        """
        ip, gw = str(ipaddress.ip_interface(self.mgmt_address_ipv4).ip), self.mgmt_gw_ipv4
        vrnetlab.run_command(["ping", "-c", "1", "-W", "2", gw])
        neigh = vrnetlab.run_command(["ip", "neigh", "show", gw])[0].decode()
        gw_mac = re.search(r"lladdr (\S+)", neigh)
        if not gw_mac:
            self.logger.error(f"No MAC address for the gateway {gw}: {neigh!r}")
            return False
        for cmd in (
            f"ip netns delete {API_NETNS}",  # a restarted container still has its file
            "ip link delete fmgapi0",
            f"ip netns add {API_NETNS}",
            f"ip link add fmgapi0 type veth peer name fmgapi1 netns {API_NETNS}",
            "ip link set fmgapi0 up",
            f"ip -n {API_NETNS} link set fmgapi1 address {gw_mac[1]} up",
            f"ip -n {API_NETNS} addr add {API_CLIENT}/32 dev fmgapi1",
            f"ip -n {API_NETNS} route add {ip} dev fmgapi1",
            f"ip -n {API_NETNS} neigh replace {ip} lladdr {self.mgmt_mac} nud permanent dev fmgapi1",
            "tc qdisc add dev fmgapi0 clsact",
            "tc filter add dev fmgapi0 ingress protocol ip flower action mirred egress redirect dev tap0",
            f"tc filter add dev tap0 ingress prio 1 protocol ip flower dst_ip {API_CLIENT}"
            " action mirred egress redirect dev fmgapi0",
        ):
            vrnetlab.run_command(cmd.split())
        return True

    def remove_adom_ca(self):
        """See adom_ca.py. Once before the node is ready, then in the background for ADOMs created later."""
        if self.adom_ca_watch:  # QEMU was restarted, which made a new tap: start over
            self.adom_ca_watch.terminate()
            self.adom_ca_watch.wait()
            self.adom_ca_watch = None
        if not self.open_api_path():
            return
        cmd = ["ip", "netns", "exec", API_NETNS, "/adom_ca.py", self.mgmt_address_ipv4.split("/")[0]]
        env = {**os.environ, "FMG_PASSWORD": self.password}
        if subprocess.run([*cmd, "--once"], env=env).returncode:
            self.logger.error("The CA in the ADOMs was not removed: policy installs to evaluation FortiGates will fail")
        self.adom_ca_watch = subprocess.Popen(cmd, env=env)

    def startup_config(self):
        if os.path.exists(STARTUP_CONFIG_FILE):
            with open(STARTUP_CONFIG_FILE) as f:
                cmds = commands(f.read())
            if cmds:
                refused = self.run(cmds)
                for cmd, out in refused:
                    self.logger.error(f"FortiManager REJECTED config line {cmd!r}: {out}")
                if refused:
                    self.logger.error(f"STARTUP CONFIG INCOMPLETE: {len(refused)} of {len(cmds)} lines rejected")
                else:
                    self.logger.info(f"Startup config applied ({len(cmds)} lines)")


class FortiManager(vrnetlab.VR):
    def __init__(self, hostname, username, password, conn_mode):
        super().__init__(username, password, mgmt_passthrough=True)
        self.vms = [FortiManager_vm(hostname, username, password, conn_mode)]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="FortiManager for vrnetlab")
    parser.add_argument("--trace", action="store_true", help="enable trace level logging")
    parser.add_argument("--hostname", default="fortimanager")
    parser.add_argument("--username", default="admin", help="ignored: the user is always admin")
    parser.add_argument("--password", default=os.getenv("PASSWORD", DEFAULT_PASSWORD))
    parser.add_argument("--connection-mode", default="tc")
    args = parser.parse_args()

    logging.basicConfig(format="%(asctime)s: %(module)-10s %(levelname)-8s %(message)s")
    logger = logging.getLogger()
    logger.setLevel(TRACE_LEVEL_NUM if args.trace else logging.DEBUG)

    if not valid_password(args.password):
        logger.warning(f"The password does not meet FortiManager's policy, using {DEFAULT_PASSWORD}")
        args.password = DEFAULT_PASSWORD

    vrnetlab.boot_delay()
    vr = FortiManager(args.hostname, "admin", args.password, args.connection_mode)
    # a restarted container still holds the "running" of its previous boot
    vr.update_health(1, "starting")
    lab_fgfm.announce()
    vr.start()
