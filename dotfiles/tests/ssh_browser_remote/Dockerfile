# Plays the remote host in test_ssh_browser_integration.py. Python 3.10 is the
# oldest version that ssh_browser.py supports.
FROM python:3.10-slim-bookworm
RUN apt-get update \
  && apt-get install -y --no-install-recommends openssh-server tmux \
  && rm -rf /var/lib/apt/lists/* \
  && mkdir -p /run/sshd \
  && useradd --create-home --shell /bin/sh dev \
  && usermod --password '*' dev \
  && useradd --create-home --shell /bin/sh stranger
CMD ["/usr/sbin/sshd", "-D", "-e", "-f", "/remote/sshd_config"]
