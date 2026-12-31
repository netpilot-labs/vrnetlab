#!/bin/bash
# Runs INSIDE BIG-IP. Merges the startup config, prints the device's own error when it is refused,
# and always puts the access settings (management address, admin and root login, SSH) back afterwards.
# Safe to run again, e.g. once a license is active:
#   bash: /shared/startup-config/apply.sh
#   tmsh: run util bash -c /shared/startup-config/apply.sh
D=${STARTUP_DIR:-/shared/startup-config}
CFG=$D/startup-config.cfg
umask 077
[ -s "$CFG" ] || { echo "no startup config at $CFG"; exit 2; }

failed() { # BIG-IP messages are <8 hex digits>:<severity>:, severity 0-3 is an error
  grep -qE '[0-9a-f]{8}:[0-3]: |Syntax Error|Unexpected Error' "$1"
}

# "list" prints config syntax, so what we save here can be merged straight back.
# It does not show root, whose password a config can change too.
root=$(getent shadow root | cut -d: -f2)
{
  [ -n "$root" ] && printf 'auth user root {\n    encrypted-password "%s"\n}\n' "$root" &&
    tmsh -q list sys global-settings mgmt-dhcp &&
    tmsh -q list sys management-ip &&
    tmsh -q list sys management-route &&
    tmsh -q list auth source type &&
    tmsh -q list auth user admin &&
    tmsh -q list sys sshd allow login port
} > "$D/access.scf" 2> "$D/access.err" || {
  echo "could not save the access settings, startup config not applied:"
  cat "$D/access.err"
  rm -f "$D/access.scf"
  exit 3
}
mgmt=$(tmsh -q list sys management-ip one-line | awk '{print $3}')

tmsh -q load sys config merge file "$CFG" > "$D/result.log" 2>&1
rc=$?
if [ $rc -eq 0 ] && failed "$D/result.log"; then rc=1; fi
cat "$D/result.log"

tmsh -q load sys config merge file "$D/access.scf" > "$D/access.log" 2>&1
arc=$?
for ip in $(tmsh -q list sys management-ip one-line | awk '{print $3}'); do
  grep -qxF "$ip" <<< "$mgmt" || tmsh -q delete sys management-ip "$ip"
done
if [ $arc -ne 0 ] || failed "$D/access.log"; then
  echo "restoring the access settings failed:"
  cat "$D/access.log"
  rc=4
fi
rm -f "$D/access.scf"
tmsh -q save sys config > /dev/null || { echo "save sys config failed"; [ $rc -ne 0 ] || rc=5; }
exit $rc
