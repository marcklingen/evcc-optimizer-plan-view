FROM python:3.13-alpine

LABEL org.opencontainers.image.title="evcc-optimizer-plan-view" \
      org.opencontainers.image.description="Archive evcc optimizer plans and compare them with what actually happened" \
      org.opencontainers.image.licenses="MIT"

WORKDIR /srv
COPY service.py /srv/service.py
COPY VERSION /srv/VERSION
COPY README.md /srv/README.md
COPY static /srv/static
# Default configuration; mount your own config.yaml at /config/config.yaml to override.
COPY config.yaml /config/config.yaml

ENV CONFIG_FILE=/config/config.yaml \
    TZ=Europe/Berlin \
    PYTHONUNBUFFERED=1

VOLUME ["/data/optimizer-archive"]
EXPOSE 7085

CMD ["python", "-u", "/srv/service.py"]
