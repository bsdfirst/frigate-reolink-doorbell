"""Generate the OFFLINE placeholder card at container startup.

The card uses the same geometry and H.264 parameters as the re-encode
path so that MediaMTX can splice between the looping card and an
injected clip without re-encoding. Generation always uses software
libx264 regardless of HWACCEL: this is a one-off cost on a four-second
clip at container start, so the small wall-clock saving from VAAPI is
not worth the extra startup-path complexity (and avoids needing
/dev/dri at boot for installs that only later choose to enable VAAPI).
"""

import os
import logging
import subprocess

import config

log = logging.getLogger("offline")


def ensure_offline_card():
    path = config.OFFLINE_PATH
    if os.path.exists(path) and not config.OFFLINE_REGEN:
        log.info("offline card present, regen disabled: %s", path)
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    cmd = [
        "ffmpeg", "-hide_banner", "-y",
        "-f", "lavfi",
        "-i", f"color=c=black:s={config.OUT_WIDTH}x{config.OUT_HEIGHT}:d=4:r={config.OUT_FPS}",
        "-f", "lavfi",
        "-i", "anullsrc=channel_layout=mono:sample_rate=16000",
        "-vf", (
            f"drawtext=fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf:"
            f"text='{config.OFFLINE_TEXT}':fontcolor=white:"
            f"fontsize={config.OFFLINE_FONTSIZE}:x=(w-text_w)/2:y=(h-text_h)/2"
        ),
        "-c:v", "libx264",
        "-profile:v", config.OUT_PROFILE,
        "-level", config.OUT_LEVEL,
        "-pix_fmt", "yuv420p",
        "-g", config.OUT_GOP,
        "-c:a", "aac", "-profile:a", "aac_low", "-ar", "16000", "-ac", "1",
        "-f", "mp4",
        "-shortest", tmp,
    ]
    log.info("generating offline card: %s", " ".join(cmd))
    subprocess.run(cmd, check=True)
    os.rename(tmp, path)  # atomic move into place
    log.info("offline card ready: %s", path)
