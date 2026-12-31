# f5_bigip / F5 BIG-IP VE

vrnetlab image for F5 BIG-IP VE.

## Building the docker image

1. Download BIG-IP VE in KVM/qcow2 format from F5 (requires login/access).
2. Place the qcow2 in this directory (e.g. `BIGIP-17.5.1.3-0.0.19.qcow2`).
3. Run `make`. The image will be tagged `vrnetlab/f5_bigip-ve:<version>` (or `DOCKER_REGISTRY/…` if set).

## Runtime/Initial Boot details

- Management IP/route automation:
  - Primary: cloud-init seeds `cidata.iso` with the container’s `eth0` IP/gateway in passthrough mode and disables mgmt DHCP.
  - Fallback: if a forced password change blocks cloud-init, console automation waits for `mcpd` to be running, applies mgmt IP + default route, and saves config.
- Password automation:
  - Defaults: `PASSWORD` (admin, default `admin`), `ROOT_PASSWORD` (root, default `default`).
  - If a forced password change is required, console automation sets both root and admin to `F5_NEW_PASSWORD` (default `Labl@b!234`) and saves config.
  - Admin is explicitly aligned to the chosen password so GUI login does not prompt for a change.
  - Default interfaces (1 MGMT/3 Dataplane)

## Startup config

containerlab's `f5_bigip-ve` kind has no `startup-config` option, but binds `<lab dir>/<node>/config` to `/config`.
Put a file in BIG-IP config syntax there as `startup-config.cfg` before the deploy:

- It is merged (`load sys config merge`) once per fresh disk, after the management address and passwords are set.
  A container restart does not merge it again.
- A refused config is refused whole: nothing in it is applied. BIG-IP's own error goes to `docker logs` as
  `STARTUP CONFIG REJECTED`; the node still becomes healthy.
- Management address and route, admin and root logins and SSH settings are saved before the merge and put back after it.
- Without a license BIG-IP refuses pools, monitors and virtual servers. After activating one, run the merge again on
  the device: `/shared/startup-config/apply.sh` in bash, or `run util bash -c /shared/startup-config/apply.sh` in tmsh.

## Device identity

F5 ties a license to the machine it was activated on. The VM's UUID and management MAC are derived from the lab and
node name, so a redeploy of the same node is the same machine. `UUID` and `CLAB_MGMT_MAC` override them. Two labs with
the same lab and node name on different hosts get the same identity: set `UUID` where that matters.

## NetPilot fork

Only this folder follows upstream. The Makefile sets `DONT_COPY_COMMON`, so `vrnetlab.py` comes from the base image
named in the Dockerfile and the fork's `common/`, used by the other vendors, is not involved.
Tests: `python3 -m unittest f5_bigip/test_f5_bigip.py`.

## Tested image

- BIGIP-17.5.1.3-0.0.19.qcow2

## System requirements

- CPU: 4 vCPU
- RAM: 8 GB
- Disk: space for the qcow2 + overlay (<10 GB typical)
