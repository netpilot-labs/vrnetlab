# Fortinet FortiManager

## Building the docker image

Unzip Fortinet's KVM "New deployment" file (`FMG_VM64_KVM-v7.6.9...out.kvm.zip`), put the disk in this folder as
`fmg-v7.6.9.qcow2` (Fortinet names it `fmg.qcow2` in every version) and run `make`. The image is
`vrnetlab/fortinet_fortimanager:7.6.9`.

## Running it

containerlab has no FortiManager kind: use `generic_vm`. The user is `admin`. The password is `PASSWORD` when it meets
FortiManager's policy (8 characters, upper and lower case, a digit, a special character), else `Fortinet!1234`.
`port1` is the management interface and has the container's address; `eth1` is `port2`, and so on.
The VM gets 8 GB of memory and 4 vCPUs, enough for a lab; set `QEMU_MEMORY` (MB) for more.

```yaml
topology:
  nodes:
    fmg:
      kind: generic_vm
      image: vrnetlab/fortinet_fortimanager:7.6.9
      env: {USERNAME: admin, PASSWORD: "Fortinet!1234"}
      binds: ["fmg.cfg:/config/startup-config.cfg"]  # optional
```

A startup config is applied line by line, once per fresh disk. A refused line is in `docker logs` as `REJECTED config
line`, with a `STARTUP CONFIG INCOMPLETE` total; the node still becomes healthy. It holds FortiManager's own settings
only: ADOMs, managed devices and policy packages are in its database, not in its CLI config.

## What the launcher sets

After the startup config, and again at each start: the address and route of `port1`, the hostname, JSON-RPC for `admin`,
and what FortiManager needs to manage evaluation FortiGates:

- `fgfm-allow-vm` and the lab CA (`../lab-fgfm`).
- `verify-install optimal`: FortiManager 7.6 compares a setting that an evaluation FortiGate 7.6 does not have (`vpn ssl
  settings`, `banned-cipher`) and calls every install failed. With `optimal` an install fails only when the device
  refuses a command.
- `<adom>_CA3` is deleted from each ADOM, from new ones within seconds (`adom_ca.py`): an evaluation FortiGate refuses
  it. This uses the `admin` password the node was deployed with; if it is changed, ADOMs created later keep the CA.

Its two routes are numbers 65534 and 65535. FortiManager prefers the lowest number, so a default route of your own wins
over the one of `port1`.

A FortiGate is added by its management address. An evaluation FortiGate holds 3 policies. One licensed after it was
deployed has a new serial number and Fortinet's own certificate: run `unset local-cert` in its `config system
central-management`.

Tests: `python3 -m unittest tests/test_fortinet.py` in the repo root.
