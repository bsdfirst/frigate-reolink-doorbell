# Reolink ingest FTP server.
#
# Debian-based rather than Alpine: Intel QSV (Quick Sync) hardware
# acceleration needs the Intel media driver stack, which is far simpler to
# install correctly on Debian. The image carries ffmpeg + the Intel VAAPI/
# QSV runtime so HWACCEL=qsv works once enabled.

FROM python:3.12-slim

RUN echo "deb http://deb.debian.org/debian trixie main non-free non-free-firmware" \
      > /etc/apt/sources.list.d/nonfree.list \
    && apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        intel-media-va-driver-non-free \
        vainfo \
        fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir pyftpdlib

WORKDIR /app
COPY app/ /app/

EXPOSE 21 30000-30009

CMD ["python3", "server.py"]
