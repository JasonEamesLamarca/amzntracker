FROM python:3.15-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DB_PATH=/data/prices.db
# Run as an unprivileged user; /data (the database) is the only place it writes.
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin amzntracker \
 && mkdir /data && chown amzntracker /data
WORKDIR /srv
COPY app /srv/app
USER amzntracker
EXPOSE 8090
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT','8090'), timeout=4)"
CMD ["python", "-m", "app.server"]
