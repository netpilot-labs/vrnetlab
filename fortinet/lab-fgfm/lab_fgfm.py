"""Lets a FortiManager manage evaluation FortiGates of the same lab.

A FortiManager accepts a FortiGate only when the certificate it presents names its serial number.
An evaluation FortiGate's own certificate does not ("Probe failed"), so in a lab with a FortiManager
its launcher gives it one, signed by the lab CA that every FortiManager of ours trusts. The CA's key is
public on purpose: it signs nothing but lab devices.

A FortiManager's launcher announces itself on the management network. A FortiGate that never hears
one of its own lab is left as it was.
"""

import logging
import os
import secrets
import socket
import subprocess
import tempfile
import threading
import time

PORT = 10541
INTERVAL = 5
CA_CERT = "/lab-ca.crt"
CA_KEY = "/lab-ca.key"

logger = logging.getLogger()


def announcement():
    return b"netpilot-fortimanager " + os.environ.get("CLAB_LABEL_CONTAINERLAB", "").encode()


def _announce():
    while True:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                s.sendto(announcement(), ("255.255.255.255", PORT))
        except OSError as e:
            logger.debug(f"FortiManager announcement not sent: {e}")
        time.sleep(INTERVAL)


def _listen(heard):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("", PORT))
        while s.recv(256) != announcement():
            pass
    logger.info("This lab has a FortiManager")
    heard.set()


def announce():
    threading.Thread(target=_announce, daemon=True).start()


def listen():
    """An event that is set once a FortiManager of this lab was heard."""
    heard = threading.Event()
    threading.Thread(target=_listen, args=(heard,), daemon=True).start()
    return heard


def issue(serial, ca_cert=CA_CERT, ca_key=CA_KEY):
    """(private key, certificate) in PEM for the device with this serial number."""
    with tempfile.TemporaryDirectory() as d:
        key, csr, crt = (os.path.join(d, n) for n in ("key", "csr", "crt"))
        for cmd in (
            ["genrsa", "-traditional", "-out", key, "2048"],
            ["req", "-new", "-key", key, "-subj", f"/CN={serial}", "-out", csr],
            ["x509", "-req", "-in", csr, "-CA", ca_cert, "-CAkey", ca_key, "-days", "7300",
             "-set_serial", str(secrets.randbits(63)), "-out", crt],
        ):  # fmt: skip
            # the launchers reap children themselves, so an exit code can be lost: the files are the proof
            subprocess.run(["openssl", *cmd], capture_output=True)
        with open(key) as k, open(crt) as c:
            return k.read().strip(), c.read().strip()
