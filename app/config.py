"""
Configuration for the Reolink ingest server. All values overridable by
environment variable so nothing is baked into the image.
"""

import os


def _env_int(name, default):
    """Read an int env var. An unset OR empty value returns `default` -
    important because docker-compose's ${VAR:-} substitution passes the
    empty string when VAR is not set in .env, and int("") would crash."""
    v = os.environ.get(name)
    if v is None or v.strip() == "":
        return default
    return int(v)


# --- FTP server ----------------------------------------------------------
FTP_USER = os.environ.get("FTP_USER", "reolink")
FTP_PASS = os.environ.get("FTP_PASS", "changeme")
FTP_PORT = _env_int("FTP_PORT", 21)

# Passive port range. Must match the published range in docker-compose and
# any firewall rule between the camera and the host.
PASV_MIN = _env_int("PASV_MIN", 30000)
PASV_MAX = _env_int("PASV_MAX", 30009)

# Address the camera reaches the server on, advertised in FTP passive-
# mode replies (the host's LAN IP from the camera's perspective, NOT a
# container IP). If unset or empty, pyftpdlib falls back to the control
# connection's local address - that is usually correct only when the
# server is not behind any NAT, including the Docker bridge, so prefer
# to set this explicitly.
MASQUERADE = os.environ.get("MASQUERADE_ADDRESS") or None

# --- ingest buffer -------------------------------------------------------
# Bytes buffered before ffmpeg is started. Gives ffmpeg slack so a later gap
# in FTP supply does not immediately starve it. Larger = smoother start but
# more latency before the stream goes live.
PREFILL_BYTES = _env_int("PREFILL_BYTES", 96 * 1024)   # about 200ms of doorbell

# Hard cap on bytes held in the ingest buffer. When full, the FTP write()
# blocks, back-pressure reaches the camera via TCP, and ingest cannot run
# more than this far ahead of ffmpeg's consumption. Keep this BELOW a typical
# clip size, or the whole upload fits in the buffer, nothing ever blocks, and
# the camera-throttling property is lost.
BUFFER_MAX_BYTES = _env_int("BUFFER_MAX_BYTES", 4 * 1024 * 1024)  # just enough to prevent stutters

# Sanity-check the buffer relationship. If PREFILL > MAX, the FTP write()
# loop would fill the buffer (blocking on space) before ffmpeg is ever
# spawned, deadlocking the upload. Fail fast at import time rather than
# discovering it on the first event.
if PREFILL_BYTES > BUFFER_MAX_BYTES:
    raise ValueError(
        f"PREFILL_BYTES ({PREFILL_BYTES}) must be <= BUFFER_MAX_BYTES "
        f"({BUFFER_MAX_BYTES}); otherwise the buffer fills before ffmpeg "
        f"is started and the upload deadlocks."
    )

# --- RTSP output ---------------------------------------------------------
RTSP_URL = os.environ.get(
    "RTSP_URL", "rtsp://reolink-mediamtx:8554/reolink_doorbell"
)

# --- ffmpeg --------------------------------------------------------------
# ENCODE_MODE:
#   "copy"     - pass the camera's HEVC bitstream through untouched. Lowest
#                cost, but the offline card must then match the camera's
#                codec exactly and the splice depends on the camera's
#                stream parameters.
#   "reencode" - decode and re-encode to fixed H.264 parameters so every
#                injected clip is identical and the MediaMTX splice with
#                the offline card is deterministic. Recommended.
ENCODE_MODE = os.environ.get("ENCODE_MODE", "reencode").lower()

# HWACCEL selects the ffmpeg hardware-acceleration backend used for the
# re-encode path. Two values are supported:
#   "vaapi" - Linux VAAPI via /dev/dri/renderD128. Covers Intel iGPUs
#             (iHD driver) and AMD GPUs (Mesa Gallium driver) with no
#             code-side difference between the two - the image carries
#             both drivers.
#   "none"  - software libx264. Fine for one short clip at a time on any
#             modern CPU.
# Intel QSV and Nvidia NVENC are deliberately NOT supported - see the
# README's VAAPI section for the reasoning.
HWACCEL = os.environ.get("HWACCEL", "none").lower()

# Fixed output video parameters (re-encode mode). The offline.mp4 MUST be
# generated to match these exactly for a clean splice.
OUT_PROFILE = os.environ.get("OUT_PROFILE", "high")
OUT_LEVEL = os.environ.get("OUT_LEVEL", "5.0")
OUT_GOP = os.environ.get("OUT_GOP", "30")

# Fixed output video geometry (re-encode mode). offline.mp4 is generated to
# match these, so the splice with injected clips is exact.
OUT_WIDTH = _env_int("OUT_WIDTH", 2048)
OUT_HEIGHT = _env_int("OUT_HEIGHT", 2048)
OUT_FPS = _env_int("OUT_FPS", 15)

# Offline placeholder card.
OFFLINE_TEXT = os.environ.get("OFFLINE_TEXT", "OFFLINE")
OFFLINE_FONTSIZE = _env_int("OFFLINE_FONTSIZE", 200)
OFFLINE_PATH = os.environ.get("OFFLINE_PATH", "/offline/offline.mp4")
OFFLINE_REGEN = os.environ.get("OFFLINE_REGEN", "true").strip().lower() in (
    "true", "yes", "1", "on",
)

# Seconds to wait for ffmpeg to flush and exit after stdin closes before
# we send it SIGKILL.
FFMPEG_EXIT_TIMEOUT = _env_int("FFMPEG_EXIT_TIMEOUT", 15)

# Log level for this script (DEBUG/INFO/WARNING/...).
LOGLEVEL = os.environ.get("LOGLEVEL", "INFO").upper()

# Log level passed to ffmpeg's -loglevel flag. Defaults to "warning"
# rather than inheriting LOGLEVEL because ffmpeg is much chattier than
# we are and "info" buries the useful messages in a wall of per-frame
# spam.
FFMPEG_LOGLEVEL = os.environ.get("FFMPEG_LOGLEVEL", "warning").lower()


def ffmpeg_command():
    """Build the ffmpeg argv for streaming one uploaded clip to RTSP.

    Input is a fragmented mp4 arriving on stdin (pipe:0). '-f mp4' is given
    explicitly because a pipe is not seekable and ffmpeg cannot probe it by
    extension.
    """
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel", FFMPEG_LOGLEVEL,
    ]

    # Hardware-accelerated decode (re-encode mode only).
    if ENCODE_MODE == "reencode" and HWACCEL == "vaapi":
        cmd += [
            "-hwaccel", "vaapi",
            "-hwaccel_device", "/dev/dri/renderD128",
            "-hwaccel_output_format", "vaapi",
        ]

    # Input: fragmented mp4 on stdin, paced to real time.
    cmd += [
        "-re",
        "-f", "mp4",
        "-i", "pipe:0",
    ]

    # Video codec.
    if ENCODE_MODE == "copy":
        cmd += ["-c:v", "copy"]
    elif HWACCEL == "vaapi":
        cmd += [
            "-vf", f"scale_vaapi=w={OUT_WIDTH}:h={OUT_HEIGHT}",
            "-r", str(OUT_FPS),
            "-c:v", "h264_vaapi",
            "-profile:v", OUT_PROFILE,
            "-level", OUT_LEVEL,
            "-g", OUT_GOP,
        ]
    else:  # software re-encode
        cmd += [
            "-vf", f"scale={OUT_WIDTH}:{OUT_HEIGHT}",
            "-r", str(OUT_FPS),
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-profile:v", OUT_PROFILE,
            "-level", OUT_LEVEL,
            "-g", OUT_GOP,
        ]

    # Audio: AAC passes through fine in all modes; no reason to re-encode.
    cmd += ["-c:a", "copy"]

    # Output: RTSP to MediaMTX over TCP.
    cmd += [
        "-f", "rtsp",
        "-rtsp_transport", "tcp",
        RTSP_URL,
    ]
    return cmd
