# Reolink ingest FTP server.
#
# Debian (trixie) rather than Alpine: VAAPI hardware acceleration needs
# vendor video drivers (Intel iHD, AMD/Mesa) which are far simpler to
# install correctly on glibc Debian than on musl-libc Alpine.
#
# The image carries ffmpeg plus BOTH VAAPI driver families:
#
#   intel-media-va-driver-non-free  - Intel's iHD driver, the modern
#                                     driver for Gen8+ Intel iGPUs.
#   mesa-va-drivers                 - Mesa Gallium VAAPI; provides
#                                     radeonsi_drv_video.so for AMD GPUs
#                                     and also serves as a fallback on
#                                     older Intel hardware.
#
# At runtime libva picks the right driver for whatever GPU sits behind
# /dev/dri/renderD128 - there is no build-time choice and no Python-side
# branching for vendor.
#
# Hosts without a usable GPU should set HWACCEL=none and software
# libx264 is used (plenty for one short clip at a time on any modern CPU).
#
# Intel QSV and Nvidia NVENC are intentionally NOT supported:
#   - QSV would add libmfx / oneVPL runtime packages without any benefit
#     over VAAPI on the same Intel hardware (both ultimately hit the
#     same Quick Sync media engine; VAAPI is the lighter wrapper).
#   - NVENC would require the NVIDIA Container Toolkit, a different
#     device-mapping scheme, and a different ffmpeg codec path - real
#     extra surface area for a workload that already runs comfortably
#     on VAAPI or modern-CPU software encoding.

FROM python:3.12-slim

RUN echo "deb http://deb.debian.org/debian trixie main non-free non-free-firmware" \
      > /etc/apt/sources.list.d/nonfree.list \
    && apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        intel-media-va-driver-non-free \
        mesa-va-drivers \
        vainfo \
        fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir pyftpdlib

WORKDIR /app
COPY app/ /app/

EXPOSE 21 30000-30009

CMD ["python3", "server.py"]
