# The Linux test image of tests/run_linux.sh: Kali, a normal user, a clean home. Built without a build context
# (`docker build - < this file`), so nothing of the host can enter it.
FROM kalilinux/kali-rolling
# python3 + pytest: the suite; git, procps (/bin/ps), rsync: ccbridge calls them; lsof: the pty host's tests;
# nodejs: the board's page tests (skipped without it); zsh: Kali's own login shell, which the pane tests start
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      ca-certificates git lsof nodejs procps python3 python3-pytest rsync tzdata zsh \
 && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --uid 1000 --shell /bin/bash tester
ENV LANG=C.UTF-8
USER tester
WORKDIR /home/tester
