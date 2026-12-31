VENDOR=Fortinet
NAME=FortiManager
IMAGE_FORMAT=qcow2
IMAGE_GLOB=fmg-v*.qcow2

# match versions like:
# fmg-v7.6.9.qcow2
VERSION=$(shell echo $(IMAGE) | sed -e 's/^fmg-v\([0-9][0-9.]*\)\.qcow2$$/\1/')

-include ../../makefile-sanity.include
-include ../../makefile.include

docker-pre-build:
	cp ../lab-fgfm/lab_fgfm.py ../lab-fgfm/lab-ca.crt docker/
