ARG BUILD_FROM=ghcr.io/ovyon/base-python:3.14-alpine3.22-2026.05.0
FROM ${BUILD_FROM}

RUN apk add --no-cache \
    alsa-lib \
    alsa-utils \
    pulseaudio \
    pulseaudio-utils \
    ffmpeg \
    gcc \
    musl-dev \
    python3-dev

WORKDIR /app

COPY aion/requirements.txt /app/
RUN pip3 install --no-cache-dir -r requirements.txt

COPY aion/ /app/aion/

COPY run.sh /
RUN chmod a+x /run.sh

CMD ["/run.sh"]
