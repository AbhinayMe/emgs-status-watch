FROM python:3.13-alpine
ENV PYTHONUNBUFFERED=1 \
    EMGS_DB_FILE=/data/emgs.db \
    EMGS_STATE_FILE=/data/state.json \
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
CMD ["python3", "/app/emgs_status_watch.py", "--loop"]
