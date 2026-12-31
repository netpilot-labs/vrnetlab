# lab-fgfm

Shared by `../fortimanager` and `../fortigate`, copied into both images at build time: lets a FortiManager manage the
evaluation FortiGates of its lab with nothing to set up. The reasons are in `lab_fgfm.py`.

- `lab-ca.crt`, `lab-ca.key`: the lab CA. FortiManager trusts it, each evaluation FortiGate gets a certificate from it.
  The key is public: never trust this CA outside a lab. It is fixed so that a saved config or a redeploy of one node
  still matches the others.
- A FortiGate is touched only after it heard a FortiManager of its own lab (UDP broadcast, port 10541, on the
  management network). In any other lab it behaves as if this folder did not exist.
