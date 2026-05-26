# Reolink doorbell ingest stack

Presents a Reolink battery doorbell's motion clips to Frigate as a continuous
RTSP camera. Battery Reolink cameras do not expose RTSP - they upload
fragmented-mp4 clips over FTP on motion. This stack receives those uploads
and re-presents them as a persistent RTSP stream that always exists.

## How it works

```
doorbell --FTP--> reolink-ingest --RTSP--> reolink-mediamtx --RTSP--> frigate
                  custom FTP server        persistent RTSP path
                  buffers + ffmpeg         offline card between clips,
                                           injected clip during one
```

- **reolink-ingest** - a custom Python FTP server (pyftpdlib). Its virtual
  filesystem writes nothing to disk. An uploaded `.mp4` is streamed into a
  bounded in-memory buffer; a feeder thread drains that buffer into `ffmpeg`,
  which publishes to MediaMTX over RTSP. Any non-`.mp4` upload is discarded.
- **reolink-mediamtx** - holds the always-present `reolink_doorbell` RTSP
  path. Loops `offline.mp4` (the OFFLINE card) when nothing is publishing;
  carries the injected clip while the ingest `ffmpeg` publishes.
- **frigate** - separate, pre-existing stack. Consumes the RTSP path.

The doorbell's mp4 is fragmented (moof/mdat fragments), which lets ffmpeg
decode it progressively as it uploads rather than waiting for the complete
file.

## Why the buffer

The FTP upload arrives fast (10 GbE); ffmpeg consumes at real time (`-re`).
A bounded buffer decouples the two:

- The FTP transfer completes immediately - the camera is not held waiting
  for the clip to finish playing.
- `BUFFER_MAX_BYTES` caps how far ingest may run ahead of ffmpeg. If a clip
  is larger than the cap, the FTP `write()` blocks, back-pressure reaches the
  camera via TCP, and the camera is throttled rather than the buffer growing
  without bound.
- `PREFILL_BYTES` of data are buffered before ffmpeg starts, giving it slack
  so a gap in FTP supply does not immediately starve it.

## Files

| File | Purpose |
|------|---------|
| `app/server.py`  | FTP server entrypoint |
| `app/vfs.py`     | virtual filesystem - intercepts uploads, fakes dirs |
| `app/writers.py` | bounded-buffer mp4-to-ffmpeg feeder; null sink |
| `app/offline.py` | generates the OFFLINE card at startup |
| `app/config.py`  | configuration + ffmpeg command builder |
| `Dockerfile`     | ingest image (ffmpeg + Intel VAAPI runtime) |
| `docker-compose.yml` | ingest + mediamtx services |
| `mediamtx.yml`   | MediaMTX config |
| `.env.example`   | copy to `.env`, fill in |

## Configuration

All settings are environment variables, set in `docker-compose.yml`.

| Variable | Purpose |
|----------|---------|
| `FTP_USER` / `FTP_PASS` | camera's FTP login |
| `PASV_MIN` / `PASV_MAX` | FTP passive port range |
| `MASQUERADE_ADDRESS` | server IP the camera reaches (passive-mode advert) |
| `RTSP_URL` | where ingest publishes - the MediaMTX path |
| `ENCODE_MODE` | `reencode` (normalise to fixed H.264) or `copy` (pass through) |
| `HWACCEL` | `vaapi` (Intel iGPU) or `none` (software libx264) |
| `OUT_WIDTH` / `OUT_HEIGHT` / `OUT_FPS` | re-encode output geometry |
| `OUT_PROFILE` / `OUT_LEVEL` / `OUT_GOP` | re-encode H.264 parameters |
| `OFFLINE_TEXT` / `OFFLINE_FONTSIZE` | OFFLINE card text |
| `PREFILL_BYTES` | bytes buffered before ffmpeg starts |
| `BUFFER_MAX_BYTES` | hard cap on the ingest buffer |
| `FFMPEG_LOGLEVEL` | ffmpeg's `-loglevel` |
| `LOG_LEVEL` | Python logging level for the ingest server |

Note: `LOG_LEVEL` (with the underscore) is the variable name the code reads.

## Bring-up

### 1. Configure

```
cp .env.example .env
# edit .env - REOLINK_FTP_PASS and INGEST_MASQUERADE_ADDRESS
```

### 2. Start

```
docker compose up --build
```

The ingest container generates `offline.mp4` on startup (matching the
re-encode output parameters) and shares it with MediaMTX over a volume. A
healthcheck holds MediaMTX back until the card exists.

### 3. Test the stream

Upload a clip by FTP, or trigger the doorbell. Watch the ingest logs for
`spawn ffmpeg`, the buffer `feed:` trace, and `ffmpeg exit rc=0`.

View the stream:

```
ffplay -rtsp_transport tcp rtsp://<host>:8556/reolink_doorbell
```

It shows the OFFLINE card, switches to the clip during an upload, and
reverts.

**Use TCP.** The stream is 2048x2048 - over UDP it loses packets and
stutters badly. Always consume it over RTSP-TCP.

### 4. Point Frigate at it

Frigate consumes `rtsp://reolink-mediamtx:8554/reolink_doorbell` (shared
Docker network) or `rtsp://<host>:8556/reolink_doorbell` (host IP). Force
TCP - use the `preset-rtsp-restream` input preset, or `-rtsp_transport tcp`
in `input_args`. UDP will stutter.

## VAAPI hardware acceleration

`HWACCEL=vaapi` uses the Intel iGPU. Requires the `/dev/dri` device mapping
and the `render` group in `docker-compose.yml`. Verify inside the container:

```
docker exec reolink-ingest vainfo
```

If VAAPI fails, set `HWACCEL=none` - software libx264 handles a single
intermittent clip comfortably on this hardware.

## Known limitations / risks

- **Concurrent uploads** - the FTP transfer completes before the feeder
  finishes streaming. If a second `.mp4` arrives while the first is still
  streaming, two ffmpeg processes publish to the same MediaMTX path and the
  result is undefined. Not currently guarded. Uncommon for a doorbell.
- **MediaMTX splice** - the OFFLINE card and the injected clip must share
  codec parameters. `offline.py` generates the card to match the re-encode
  output; if you change the encode parameters, the card regenerates to match
  on next start.
- **Corrupt / aborted uploads** - a truncated upload makes ffmpeg log
  `partial file` / NAL errors and exit early. The stream simply reverts to
  the OFFLINE card.
- **Firewall** - the camera reaches the ingest server through OPNsense.
  Allow TCP 21 and TCP `PASV_MIN`-`PASV_MAX` from the camera to the server.
