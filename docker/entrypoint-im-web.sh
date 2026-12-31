#!/bin/bash
# Author: DawsonLin
# Email: lin_dongsen@126.com
# Created: 2026-12-29
# Purpose: Start the im_web channel inside the container.
#
# The channel is stdlib-only Python, so it runs the system interpreter directly:
# no uv sync, no virtualenv, no network at start. It is a client of the bridge
# socket, not a second listener, so it needs the same TOPSAILAI_WEIXIN_STATE_DIR
# and TOPSAILAI_WEIXIN_BRIDGE_SOCKET the listener uses and nothing else.
#
# The channel's own keys (host, port, allowed hosts, upload dir) come from the
# environment the compose file sets; the gateway weixin.env is not sourced here
# because a container has no gateway directory.

set -euo pipefail

cd /opt/topsailai-weixin-im-web

exec python3 endpoints/im_web/im_web_server.py "$@"
