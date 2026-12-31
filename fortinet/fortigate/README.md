# Fortinet Fortigate

Support for the Fortinet Fortigate launched by containerlab.

## Building the docker image

Add your qcow2 image to the root of this folder.
Naming format: fortios-vX.Y.Z.qcow2

`make`

## Running the docker image manually

If you need to run the image without using containerlab:

`make docker-run-fortigate`

## In a lab with a FortiManager

Once the launcher hears a FortiManager of its lab, it allows FGFM on `port1` and gives an evaluation FortiGate a
certificate that FortiManager accepts (`../lab-fgfm`). In a lab without one nothing changes.

## Tested versions

* Fortigate 7.0.14 KVM
* Fortigate 7.0.9 and 7.6.9 KVM
