# The Makefile sets DONT_COPY_COMMON: vrnetlab.py, the healthcheck and the entrypoint come from this
# base (upstream's current code), not from our fork's older common/.
FROM ghcr.io/srl-labs/vrnetlab-base:0.3.1

ARG VERSION
ENV VERSION=${VERSION}
ARG IMAGE

RUN mkdir -p /disk
COPY $IMAGE* /disk/flash.qcow2
COPY *.py *.sh /

RUN chmod +x /launch.py /healthcheck.py /apply-startup-config.sh

EXPOSE 22 443 5000 8443 10000-10099
