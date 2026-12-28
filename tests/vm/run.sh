#!/bin/sh
# The trial of docs/design/STORE.md step 11: the core and two people, each in a Linux account of their own, in a machine that is thrown away.
#
#   tests/vm/run.sh quick     everything, with 5 minutes of work: for finding faults
#   tests/vm/run.sh attacks   the attacks from the second account alone
#   tests/vm/run.sh hour      the counted hour, with a restart of the core and a reboot of the machine
#
# Exit 0 only when every count is right; the result and the raw log are named at the end (VM_OUT=FOLDER, default ./tmp/vm).
# VM_IMAGE=FILE    the distribution's image, when it is there already (its sum is checked the same way)
# VM_PREPARED=FILE a disk with the packages in it: made when it is not there, used when it is (for debugging; it stays)
# Needs qemu-system-x86, cloud-image-utils, gpgv, git, ssh, curl. No root, no libvirt, no bridge: user networking, one port of 127.0.0.1.
exec python3 "$(dirname "$0")/host.py" "$@"
