# Author: DawsonLin
# Email: lin_dongsen@126.com
# Created: 2026-12-29
# Purpose: Build the weixin bridge image (listener + im_web) on top of the core image.
#
# The listener launches the agent through the public `topsailai` CLI
# (`topsailai workspace agent -b --json --non-interactive <workspace>`), so the
# CLI and the agent runtime must live in the same container. The image is
# therefore layered on the core image rather than built from a bare Python base:
# BASE_IMAGE names that core image and has no default, because a silent default
# would build on whatever tag happened to be around.
#
# One image carries both entry points. The listener runs as the default
# entrypoint; the im_web channel is the same image with its own entrypoint, so
# the two processes share the bridge socket and the Python dependencies without
# a second image to build and keep in step.
#
# The build context is staged by the Makefile `image` target from the same
# allowlists the deb targets use, so the image carries exactly the files the
# package carries and never a copy of the working tree.
#
# ffmpeg is deliberately NOT installed: the listener falls back to sending the
# original file when ffmpeg is absent, and the deployment does not need the
# transcode path.

ARG BASE_IMAGE
FROM ${BASE_IMAGE}

# The listener's Python dependencies, pinned by the project's own uv.lock and
# exported by the Makefile. The core image ships uv, so the lock file is
# installed with the same tool the deb path uses instead of a second, drifting
# requirements list.
COPY requirements.txt /tmp/requirements.txt
RUN uv pip install --system -r /tmp/requirements.txt && rm -f /tmp/requirements.txt

# Listener payload at /opt/topsailai-weixin: the layout the deb installs and the
# one listener/weixin_listener.py derives its sys.path from.
COPY listener-root/ /opt/topsailai-weixin/

# im_web payload at /opt/topsailai-weixin-im-web: the layout the im_web deb
# installs and the one endpoints/im_web/im_web_bridge.py derives its project
# root from.
COPY im-web-root/ /opt/topsailai-weixin-im-web/

COPY entrypoint-listener.sh /usr/local/bin/entrypoint-listener.sh
COPY entrypoint-im-web.sh /usr/local/bin/entrypoint-im-web.sh
RUN chmod 0755 /usr/local/bin/entrypoint-listener.sh /usr/local/bin/entrypoint-im-web.sh

WORKDIR /opt/topsailai-weixin

# The core image's entrypoint is /pause; this image runs a real process.
ENTRYPOINT ["/usr/local/bin/entrypoint-listener.sh"]
