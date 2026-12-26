FROM python:3.13-alpine
ENV PYTHONUNBUFFERED=1 \
    EMGS_DB_FILE=/data/emgs.db \
    EMGS_STATE_FILE=/data/state.json \
    EMGS_HEARTBEAT_DIR=/tmp/emgs-heartbeats \
    TZ=Asia/Kuala_Lumpur \
    PYTHONPATH=/app
RUN apk add --no-cache tzdata && adduser -D -u 10001 watcher && mkdir /data && chown watcher /data
# One dependency, to encrypt the passports stored for Notify me (prebuilt
# Alpine wheels, nothing to compile). Everything else is the standard library.
RUN pip install --no-cache-dir "cryptography==51.0.1"
# The package sits next to the emgs_status_watch.py launcher, so the usual
# commands work in the container.
COPY --chown=watcher src/emgs_watch /app/emgs_watch
COPY --chown=watcher emgs_status_watch.py /app/emgs_status_watch.py
USER watcher
VOLUME /data
# Healthy while the watcher and bot loops keep moving (see src/emgs_watch/health.py).
# The timeout leaves room to send the alert when that changes.
HEALTHCHECK --interval=1m --timeout=90s --start-period=30s --retries=3 \
    CMD ["python3", "/app/emgs_status_watch.py", "--healthcheck"]
CMD ["python3", "/app/emgs_status_watch.py", "--loop"]
