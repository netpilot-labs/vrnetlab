#!/usr/bin/env python3
"""Deletes the CA that FortiManager puts in every ADOM ("<adom>_CA3"), in new ADOMs too.

FortiManager adds it to each policy install. An evaluation FortiGate refuses any CA above 512 bits, so
the install is reported as failed although the policy is on the device. Nothing else refers to the CA,
and a licensed FortiGate does not need it.

    FMG_PASSWORD=... adom_ca.py <address> [--once]
"""

import json
import logging
import os
import ssl
import sys
import time
import urllib.request

INTERVAL = 10
# a refused login must not lock the admin out
LOGIN_REFUSED_WAIT = 600

logger = logging.getLogger("adom_ca")


class ApiError(Exception):
    pass


class LoginRefused(ApiError):
    pass


class Api:
    """FortiManager's JSON-RPC, as admin."""

    def __init__(self, address, password):
        self.url = f"https://{address}/jsonrpc"
        self.tls = ssl._create_unverified_context()  # its certificate is self-signed
        self.session = None
        res = self.post("exec", "/sys/login/user", {"user": "admin", "passwd": password})
        self.session = res.get("session")
        if not self.session:
            raise LoginRefused(res["result"][0]["status"]["message"])

    def post(self, method, url, data=None):
        params = {"url": url} | ({"data": data} if data else {})
        body = {"id": 1, "method": method, "params": [params], "session": self.session}
        req = urllib.request.Request(self.url, json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, context=self.tls, timeout=20) as res:
            return json.load(res)

    def __call__(self, method, url):
        """(status code, data)"""
        res = self.post(method, url)["result"][0]
        return res["status"]["code"], res.get("data")


def clean(api, done):
    """Delete the CA of every FortiGate ADOM that is not in `done` yet (a set of ADOM ids)."""
    code, adoms = api("get", "/dvmdb/adom")
    if code != 0:
        raise ApiError(f"ADOM list: code {code}")
    for adom in adoms:
        if adom["oid"] in done or adom.get("restricted_prds") not in ("fos", ["fos"], 1):
            continue
        ca = f"/pm/config/adom/{adom['name']}/obj/vpn/certificate/ca/{adom['name']}_CA3"
        if api("get", ca)[0] == 0:
            code, _ = api("delete", ca)
            if code != 0:
                raise ApiError(f"ADOM {adom['name']}: CA not deleted, code {code}")
            logger.info(f"Removed {adom['name']}_CA3 from ADOM {adom['name']}")
            # not marked done: the next round sees whether it stayed away
        else:
            done.add(adom["oid"])


def main(address, password, once):
    api, done, last_error = None, set(), None
    give_up = time.time() + 180
    while True:
        wait = 5 if once else INTERVAL
        try:
            if api is None:
                api, done = Api(address, password), set()
            clean(api, done)
            last_error = None
            if once and done:
                return 0
        # OSError: not up yet or restarting; the others: an answer that is not the API's
        except (OSError, ApiError, ValueError, KeyError) as e:
            api = None
            if isinstance(e, LoginRefused) and not once:
                wait = LOGIN_REFUSED_WAIT
            if str(e) != last_error:
                logger.warning(f"FortiManager API: {e}")
                last_error = str(e)
        if once and time.time() > give_up:
            return 1
        time.sleep(wait)


if __name__ == "__main__":
    logging.basicConfig(format="%(asctime)s: %(module)-10s %(levelname)-8s %(message)s", level=logging.INFO)
    sys.exit(main(sys.argv[1], os.environ["FMG_PASSWORD"], "--once" in sys.argv))
