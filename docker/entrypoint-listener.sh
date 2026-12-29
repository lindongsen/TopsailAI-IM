#!/bin/bash
# Author: DawsonLin
# Email: lin_dongsen@126.com
# Created: 2026-12-29
# Purpose: Start the weixin listener inside the container.
#
# The systemd unit sources the gateway weixin.env with PROJECT_DIR and
# GATEWAY_DIR set, because that file derives its defaults from those two shell
# variables. A container has no gateway directory to source, so this entrypoint
# sources the project's own config/weixin.env with PROJECT_DIR set: that file
# carries the hook bindings (TOPSAILAI_HOOK_SCRIPTS_POST_FINAL_ANSWER and the
# Hook Point modules), the plugin tool root and the message store URL, and the
# agent inherits them from the listener. Without it the agent answers but no
# reply hook runs, so the answer never reaches the bridge.
#
# Every value in config/weixin.env uses ${VAR:-default}, so the compose
# environment wins over the file's defaults.
#
# The listener is the long-lived process and owns the bridge socket, so it runs
# as PID 1's child with exec: a signal reaches it directly and no shell stays in
# between to swallow the shutdown.

set -euo pipefail

cd /opt/topsailai-weixin

PROJECT_DIR=/opt/topsailai-weixin
set -a
. /opt/topsailai-weixin/config/weixin.env
set +a

exec python3 listener/weixin_listener.py "$@"
