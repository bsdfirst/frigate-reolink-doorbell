"""
Configuration for the Reolink ingest server. All values overridable by
environment variable so nothing is baked into the image.
"""

import os

# --- FTP server ----------------------------------------------------------
FTP_USER = os.environ.get("FTP_USER", "reolink")
FTP_PASS = os.environ.get("FTP_PASS", "changeme")
FTP_PORT = int(os.environ.get("FTP_PORT", "21"))

# Passive port range. Must match the published range in docker-compose and
# the OPNsense firewall rule.
PASV_MIN = int(os.environ.get("PASV_MIN", "30000"))
PASV_MAX = int(os.environ.get("PASV_MAX", "30009"))

# Address the camera reaches the server on, advertised for passive mode.
# If unset, pyftpdlib uses the control connection's local address, which is
# usually correct when not behind NAT.
MASQUERADE = os.environ.get("MASQUERADE_ADDRESS") or None

# --- ingest buffer -------------------------------------------------------
# Bytes buffered before ffmpeg is started. Gives ffmpeg slack so a later gap
# in FTP supply does not immediately starve it. Larger = smoother start but
# more latency before the stream goes live.
PREFILL_BYTES = int(os.environ.get("PREFILL_BYTES", str(96 * 1024)))   # about 200ms of doorbell

# Hard cap on bytes held in the ingest buffer. When full, the FTP write()
# blocks, back-pressure reaches the camera via TCP, and ingest cannot run
# more than this far ahead of ffmpeg's consumption. Keep this BELOW a typical
# clip size, or the whole upload fits in the buffer, nothing ever blocks, and
# the camera-throttling property is lost.
BUFFER_MAX_BYTES = int(os.environ.get("BUFFER_MAX_BYTES", str(4 * 1024 * 1024)))  # just enough to prevent stutters

# --- RTSP output ---------------------------------------------------------
RTSP_URL = os.environ.get(
    "RTSP_URL", "rtsp://reolink-mediamtx:8554/reolink_doorbell"
)

# --- ffmpeg --------------------------------------------------------------
# ENCODE_MODE:
#   "copy"   - pass the camera's HEVC bitstream through untouched. Lowest
#              cost, but the offline card must match the camera's codec and
#              the splice depends on the camera's stream parameters.
#   "reencode" - decode and re-encode to fixed H.264 parameters so every
#              injected clip is identical and the MediaMTX splice with the
#              offline card is deterministic. Recommended for robustness.
ENCODE_MODE = os.environ.get("ENCODE_MODE", "reencode")

# Should we use hardare acceleration
HWACCEL = os.environ.get("HWACCEL", "none")

# Fixed output video parameters (re-encode mode). The offline.mp4 MUST be
# generated to match these exactly for a clean splice.
OUT_PROFILE = os.environ.get("OUT_PROFILE", "high")
OUT_LEVEL = os.environ.get("OUT_LEVEL", "5.0")
OUT_GOP = os.environ.get("OUT_GOP", "30")

# Fixed output video geometry (re-encode mode). offline.mp4 is generated to
# match these, so the splice with injected clips is exact.
OUT_WIDTH = int(os.environ.get("OUT_WIDTH", "2048"))
OUT_HEIGHT = int(os.environ.get("OUT_HEIGHT", "2048"))
OUT_FPS = int(os.environ.get("OUT_FPS", "15"))

# Offline placeholder card.
OFFLINE_TEXT = os.environ.get("OFFLINE_TEXT", "OFFLINE")
OFFLINE_FONTSIZE = int(os.environ.get("OFFLINE_FONTSIZE", "200"))
OFFLINE_PATH = os.environ.get("OFFLINE_PATH", "/offline/offline.mp4")
OFFLINE_REGEN = os.environ.get("OFFLINE_REGEN", "true").lower() == "true"

# Seconds to wait for ffmpeg to flush and exit after stdin closes.
FFMPEG_EXIT_TIMEOUT = int(os.environ.get("FFMPEG_EXIT_TIMEOUT", "15"))

# Loglevel passed to ffmpeg and this script.
LOGLEVEL = os.environ.get("LOGLEVEL", "INFO").upper()
FFMPEG_LOGLEVEL = os.environ.get("FFMPEG_LOGLEVEL", LOGLEVEL.lower())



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
