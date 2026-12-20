# The Linux test image of tests/run_linux.sh: Kali, a normal user, a clean home. Built without a build context
# (`docker build - < this file`), so nothing of the host can enter it.
FROM kalilinux/kali-rolling
# python3 + pytest: the suite; git, procps (/bin/ps), rsync: ccbridge calls them; lsof: the pty host's tests;
# nodejs: the board's page tests (skipped without it); zsh: Kali's own login shell, which the pane tests start
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      ca-certificates git lsof nodejs procps python3 python3-pytest rsync tzdata zsh \
 && rm -rf /var/lib/apt/lists/*
# Built for another processor than the machine's: the kernel starts every program through an emulator, which then stands
# first in each command line (`/mnt/lima-rosetta/rosetta /bin/zsh -l`), as on no real machine. There ps leaves that one
# word out; else it is procps's own output and exit code. A native image keeps the plain ps.
RUN sleep 9 & sleep 1; emu=$(ps -o args= -p $! | cut -d' ' -f1) \
 && case "$emu" in \
      sleep) ;; \
      /*) mv /usr/bin/ps /usr/bin/ps.real \
       && printf '#!/bin/sh\nout=$(/usr/bin/ps.real "$@"); rc=$?\n[ -z "$out" ] || printf "%%s\\n" "$out" | sed "s# %s # #; s#^%s ##"\nexit $rc\n' \
            "$emu" "$emu" > /usr/bin/ps && chmod 755 /usr/bin/ps ;; \
    esac
RUN useradd --create-home --uid 1000 --shell /bin/bash tester
ENV LANG=C.UTF-8
USER tester
WORKDIR /home/tester
