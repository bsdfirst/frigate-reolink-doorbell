# Reolink doorbell ingest stack

Frigate expects every camera to be a continuous RTSP source, but the
Reolink 2K Battery Doorbell (150°x150°, battery-powered model) is not
one: to conserve battery it stays asleep between events and exposes no
RTSP server, no ONVIF stream, and no HTTP pull endpoint - **FTP upload
is the only mechanism the camera offers for getting video off the
device**. On motion it wakes briefly, pushes a fragmented-mp4 clip to an
FTP server, and goes back to sleep. There is no stream for Frigate to
connect to, and the clips themselves are short, sporadic, and pushed
(not pulled). (The PoE and original wired-Wi-Fi Reolink doorbells are
different products entirely - they run a normal RTSP server and don't
need any of this; this stack exists specifically for the battery model.)
This stack closes that gap: it runs a custom in-memory FTP receiver that
accepts the doorbell's uploads and streams them, as they arrive, into an
ffmpeg publisher that holds a persistent RTSP path on MediaMTX. Frigate
sees a normal camera that always exists - an OFFLINE card between
events, the live clip spliced in during one.

## Is this AI slop?

Yes. And no. The code is mostly AI generated. The documentation is mostly AI
generated too - that's why there is documentation at all, let's be honest!
The architecture however is the result of hours of experimentation with
differerent approaches.

## Bugs

I wrote this to solve a problem for my own purposes. It works for my use case
in my environment. I offer it here as it may be useful to others. It is not
my intent to offer a polished product, and I certainly don't have the time
to support anyone, fix bugs, or implement features. You are very welcome
to fork this repository, and I can probably find the time to consider PRs.

## How it works

The stack is two cooperating Docker containers sitting between the
doorbell and your existing Frigate install. The first, `reolink-ingest`,
is a small custom FTP server, and the "custom" part matters: an
off-the-shelf FTP daemon writes the upload to disk and only hands it
off once the transfer has completed, which would mean Frigate sees no
video until the doorbell has finished uploading the entire clip - many
seconds of delay on every event. `reolink-ingest` instead exposes a
virtual filesystem that pipes incoming bytes straight into ffmpeg as
they arrive, so streaming begins while the upload is still in flight.
A bounded in-memory buffer sits between the FTP receive and ffmpeg to
absorb the rate mismatch (LAN-speed in, real-time-paced out). ffmpeg
publishes to the second container, `reolink-mediamtx`, which owns the
camera's RTSP path - the URL Frigate connects to - and keeps it alive
at all times: it loops a pre-generated OFFLINE card when no clip is
being published, and splices in the injected clip while ffmpeg is
publishing. Frigate sees a
single, always-on RTSP camera and has no idea the source is actually a
sequence of FTP uploads. The data flow:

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

### Fragmented mp4 - why progressive decode works

The streaming-as-the-upload-arrives trick above only works because the
doorbell uploads *fragmented* mp4: a sequence of independent moof/mdat
fragment pairs rather than the usual single front-loaded moov index.
ffmpeg can decode each fragment as it lands, with no need to seek
backward and no need to wait for a moov header that does not arrive
until end-of-file. Feed a normal (non-fragmented) mp4 in on a pipe and
ffmpeg blocks waiting for a moov it cannot see, which is exactly the
latency the custom FTP server is designed to avoid. The doorbell happens
to do the right thing here by default; nothing on the camera needs
configuring for it.

## Files

| File | Purpose |
|------|---------|
| `app/server.py`        | FTP server entrypoint |
| `app/vfs.py`           | virtual filesystem - intercepts uploads, fakes dirs |
| `app/writers.py`       | bounded-buffer mp4-to-ffmpeg feeder; null sink |
| `app/offline.py`       | generates the OFFLINE card at startup |
| `app/config.py`        | configuration + ffmpeg command builder |
| `Dockerfile`           | ingest image (ffmpeg + Intel/AMD VAAPI runtime) |
| `docker-compose.yml`   | ingest + mediamtx services |
| `mediamtx.yml`         | MediaMTX config |
| `.env.example`         | copy to `.env`, fill in per-deployment values |
| `frigate.example.yml`  | sample camera block for your existing Frigate config |
| `LICENSE`              | MIT license |

## Configuration

All settings are environment variables, set in `.env` (which
`docker-compose.yml` passes into the ingest container via `env_file:`).
Two values are **required**; everything else has a sensible default
baked into `app/config.py` and is optional. See
[`.env.example`](.env.example) for the full file, copy-ready.

| Variable | Required? | Purpose |
|----------|-----------|---------|
| `FTP_PASS` | **yes** | Password the *camera* uses to log in to *this* ingest FTP server. Set the same value here and on the camera (Settings → Surveillance → FTP on the doorbell). Not a Reolink cloud password, not a router password - a credential local to this stack. |
| `MASQUERADE_ADDRESS` | **yes** | LAN IP (or routed address) of the Docker host as the camera reaches it. Advertised back to the camera in FTP passive-mode replies. NOT a container IP, NOT 127.0.0.1, NOT the camera's own IP. |
| `FTP_USER` | no (`reolink`) | Username the camera uses to log in. Set the same value on the camera. |
| `PASV_MIN` / `PASV_MAX` | no (`30000`-`30009`) | FTP passive-mode port range. `docker-compose.yml` reads the same values to expose the matching host port range, so changing them in `.env` updates both ends - just remember to also open them on any firewall between the camera and the host. |
| `RTSP_HOST_PORT` | no (`8556`) | Host port the MediaMTX RTSP service is published on. Used only in `docker-compose.yml`'s port mapping; the in-container port stays at `8554`. Override if `8556` clashes with another service on your host. |
| `RTSP_URL` | no (publishes to local MediaMTX) | Where ingest publishes - the MediaMTX path. |
| `ENCODE_MODE` | no (`reencode`) | `reencode` (normalise to fixed H.264) or `copy` (pass camera's HEVC through untouched). |
| `HWACCEL` | no (`none`) | `vaapi` (Intel iGPU / AMD GPU via `/dev/dri`) or `none` (software libx264). |
| `RENDER_GID` | no (`109`) | Host's `render` group GID, needed inside the container for VAAPI. Ignored when `HWACCEL=none`. |
| `OUT_WIDTH` / `OUT_HEIGHT` / `OUT_FPS` | no (`2048` / `2048` / `15`) | Re-encode output geometry. |
| `OUT_PROFILE` / `OUT_LEVEL` / `OUT_GOP` | no (`high` / `5.0` / `30`) | Re-encode H.264 parameters. |
| `OFFLINE_TEXT` / `OFFLINE_FONTSIZE` | no (`OFFLINE` / `200`) | OFFLINE card text and font size. |
| `PREFILL_BYTES` | no (96 KiB) | Bytes buffered before ffmpeg starts. |
| `BUFFER_MAX_BYTES` | no (4 MiB) | Hard cap on the ingest buffer. |
| `FFMPEG_LOGLEVEL` | no (`warning`) | ffmpeg's `-loglevel`. |
| `LOGLEVEL` | no (`info`) | Python logging level for the ingest server (`DEBUG`, `INFO`, ...). |

All of these live in `.env`. Defaults for anything you leave out come
from `app/config.py` at container startup - `.env.example` documents
each one with its default value next to the commented-out line, so you
only need to uncomment what you actually want to change.

## Bring-up

### 1. Configure

```
cp .env.example .env
# edit .env - at minimum, set FTP_PASS (the password the camera will use)
# and MASQUERADE_ADDRESS (the LAN IP of this Docker host, as the camera
# will reach it).
```

### 2. Start

```
docker compose up --build
```

On startup the ingest container generates the OFFLINE card (see
[The OFFLINE card](#the-offline-card) below) and a healthcheck holds
MediaMTX back until the card exists, so by the time the RTSP path comes
up it has something to serve.

### 3. Configure the doorbell

Tell the doorbell to upload to this server. In the Reolink app, open
**your camera → Settings → FTP** and turn **FTP Upload** on, then open
**FTP Settings** and fill it in as below.

| Setting | Value |
|---------|-------|
| Server Address | the same IP you set in `MASQUERADE_ADDRESS` |
| Server Port | `21` (unless you changed `FTP_PORT`) |
| Anonymous FTP | off |
| Username | the value of `FTP_USER` (default `reolink`) |
| Password | the value of `FTP_PASS` |
| Transport Mode | `PASV` |
| Disable Plain Unencrypted FTP | off |
| Remote Directory | (leave blank) |
| Subfolder Generation Rule | does not matter - the ingest server virtualises every directory, nothing is written to disk |
| File Type | `Video` (`Image & Video` is also fine - any non-`.mp4` upload is silently discarded) |
| Resolution | `Clear` - the full-resolution main stream; Frigate will downscale it internally for detection (see [Streams: one, not two](#streams-one-not-two)) |
| FTP Postpone | `8 seconds` (the minimum the firmware allows) |
| Overwrite Strategy | off - does not matter, nothing is on disk to overwrite |

If you want better-looking recordings, raise the quality of the
**Clear** stream (bitrate, frame rate) elsewhere in the camera's
settings. By default this stack re-encodes every upload and rescales
it to `OUT_WIDTH × OUT_HEIGHT` at fixed H.264 parameters, so the
output geometry and codec settings are decided here in `.env`, not at
the camera - but the camera's source quality still sets the ceiling
on what the re-encoder has to work with.

**On-screen overlays - leave them ON.** Most Frigate guides recommend
disabling the camera-name and timestamp burn-in because changing
overlay pixels can confuse motion detection. With *this* stack the
trade-off goes the other way: the stream only ever carries real motion
events to begin with, so Frigate's per-pixel work on the overlay area
is essentially wasted - and the FTP path adds visible latency between
the real-world event and what lands in Frigate, so having a baked-in
timestamp in the recorded image makes correlating events across
systems much easier.

### 4. Test the stream

Trigger the doorbell (or upload an `.mp4` to it manually by FTP).
Watch the ingest logs for `spawn ffmpeg`, the buffer `feed:` trace,
and `ffmpeg exit rc=0`.

View the stream (replace `8556` with whatever you set
`RTSP_HOST_PORT` to in `.env`, if you overrode the default):

```
ffplay -rtsp_transport tcp rtsp://<host>:8556/reolink_doorbell
```

It shows the OFFLINE card, switches to the clip during an upload, and
reverts.

**Use TCP.** At the default 2048x2048 the stream is large enough that
UDP loses packets and stutters badly on anything but a perfect LAN.
Always consume it over RTSP-TCP.

### 5. Point Frigate at it

Frigate consumes either `rtsp://reolink-mediamtx:8554/reolink_doorbell`
(if Frigate is attached to the same Docker network as `reolink-mediamtx`)
or `rtsp://<host>:<RTSP_HOST_PORT>/reolink_doorbell` (via the published
host port, default `8556`; overridable in `.env`). Force TCP - use the
`preset-rtsp-restream` input preset. UDP will stutter.

See [`frigate.example.yml`](frigate.example.yml) for a drop-in camera
block you can paste into your existing Frigate `config.yml`.

## Streams: one, not two

Frigate usually wants two streams per camera - a full-resolution one for
recording and a low-resolution one for detection. This stack publishes
only **one** stream, the full-resolution re-encoded clip, and lets
Frigate downscale internally to whatever its `detect.width` /
`detect.height` is set to.

The reason: the doorbell only ever uploads a single fragmented-mp4 per
event, so there is no "substream" available at the source - any second
stream would have to be a second ffmpeg downscale here. But Frigate
already downscales for detection on its own host. Doing the same work in
ffmpeg here, on what is typically the same physical host as Frigate,
buys nothing and just adds an extra encode pass. So we publish one
stream and let Frigate split it into the detect, thumbnail, and
event-search uses internally.

If you would rather publish a pre-downscaled stream from this stack
(for example, because your Frigate runs on a separate, slower host),
lower `OUT_WIDTH` / `OUT_HEIGHT` in `.env`.

## The OFFLINE card

Between motion events the RTSP path serves `offline.mp4` on a loop -
this is the "OFFLINE" placeholder you see whenever the camera is not
actively uploading. It is what makes the published path *always
available* to Frigate; without it, the path would simply disappear
when nothing was publishing and Frigate would treat the camera as
unreachable.

### How it is generated

`app/offline.py` runs at container startup and produces a four-second
clip via ffmpeg: a black background of the configured output geometry
with `OFFLINE_TEXT` centred on it at `OFFLINE_FONTSIZE`. The clip is
written to `/offline/offline.mp4`, which is shared with the MediaMTX
container via a Docker volume. Generation uses **software libx264**
regardless of `HWACCEL` - it is a one-off four-second job at boot and
not worth complicating the startup path with VAAPI (and it lets the
software-only `HWACCEL=none` path generate the card without needing
`/dev/dri` at boot either).

The MediaMTX container has a `depends_on` healthcheck on the ingest
container that waits for `/offline/offline.mp4` to exist before
starting, so the RTSP path never comes up with nothing to serve.

### Why the parameters must match

For MediaMTX to splice between the looping card and an injected clip
**without re-encoding**, the two streams have to agree on codec,
profile, level, GOP size, geometry and frame rate. That is why
`offline.py` takes its parameters from the same `OUT_*` env vars that
drive the re-encode path (`OUT_WIDTH`, `OUT_HEIGHT`, `OUT_FPS`,
`OUT_PROFILE`, `OUT_LEVEL`, `OUT_GOP`) - both sides are guaranteed to
be in sync by construction. If they ever drift apart, MediaMTX has to
re-encode the join, which causes stutters at every event boundary.

### Changing any encoding or card parameter: restart the container

Because the card is rendered **once at container start**, the OFFLINE
side will not pick up changes to `.env` until the container restarts.
If you edit any of:

- `OUT_WIDTH`, `OUT_HEIGHT`, `OUT_FPS`
- `OUT_PROFILE`, `OUT_LEVEL`, `OUT_GOP`
- `OFFLINE_TEXT`, `OFFLINE_FONTSIZE`

...you **must** restart the ingest container for the change to take
effect on the card. With `OFFLINE_REGEN=true` (the default) the card
is regenerated on every start, so:

```
docker compose up -d reolink-ingest
```

is enough - docker compose recreates the container with the new env
and `offline.py` writes a fresh card matching the new parameters.

If you have set `OFFLINE_REGEN=false` (because you have replaced
`offline.mp4` with a custom card of your own) the regenerate step is
skipped on restart, and after changing encoding parameters you must
either:

- temporarily set `OFFLINE_REGEN=true` for one restart, then turn it back off, OR
- delete `/offline/offline.mp4` from the shared Docker volume (the absent file forces regeneration on next start regardless of the flag), OR
- regenerate your custom card by hand to match the new parameters.

Otherwise the stale card will remain and the splice with the freshly-
encoded clips will not be seamless.

## Hardware acceleration

This stack supports exactly two encoder paths: **VAAPI** (`HWACCEL=vaapi`)
and **software libx264** (`HWACCEL=none`). Both are first-class. There
is no Intel QSV path and no Nvidia NVENC path; the rationale is below.

### VAAPI - Intel and AMD on Linux

VAAPI is the Linux abstraction for video acceleration on the GPU. The
image carries both relevant drivers, so VAAPI works on:

- **Intel iGPUs (Gen8 and newer)** - served by the `intel-media-va-driver-non-free` (iHD) package.
- **AMD GPUs** - served by the `mesa-va-drivers` package (the Mesa Gallium VAAPI driver, `radeonsi_drv_video.so`).

libva picks the right driver at runtime based on what is behind
`/dev/dri/renderD128`, so no rebuild or build-arg is needed per vendor -
the same image runs on either. To enable VAAPI:

- the `devices: - /dev/dri:/dev/dri` mapping in `docker-compose.yml` (default: present),
- `group_add` set to the host's `render` group GID (find with
  `getent group render`; usually `109` on Debian/Ubuntu, `989` on Arch -
  override via `RENDER_GID` in `.env`),
- `HWACCEL=vaapi` in `.env`.

Verify inside the container:

```
docker exec reolink-ingest vainfo
```

You should see a driver name (`iHD` on Intel, `radeonsi` on AMD) and a
list of supported profiles. If `vainfo` errors out, VAAPI is not working
for that host - fall back to `HWACCEL=none`.

### Software (libx264)

If VAAPI is unavailable or you simply want the simplest setup, set
`HWACCEL=none` in `.env`. Software libx264 with `-preset veryfast`
handles a single intermittent doorbell clip comfortably on any modern
CPU. With `HWACCEL=none` you can also remove the `devices:` and
`group_add:` blocks from `docker-compose.yml` if your host has no
`/dev/dri` to map.

### Why not Intel QSV?

Intel Quick Sync (QSV) is Intel's proprietary, higher-level video API.
On Linux, ffmpeg's QSV codecs (`h264_qsv`, etc.) require the libmfx /
oneVPL runtime in addition to the iHD driver - more packages, larger
image, more attack surface. Crucially, **QSV and VAAPI ultimately drive
the same Intel Quick Sync media engine on the same hardware**; VAAPI is
just the lighter, more direct wrapper. For this workload - one short
clip per motion event - there is no measurable performance or quality
benefit to QSV over VAAPI on the same Intel iGPU. So we don't carry the
dependency.

### Why not Nvidia NVENC?

NVENC is a different beast: it uses the proprietary Nvidia driver stack
(no VAAPI), requires the **NVIDIA Container Toolkit** to expose the GPU
to the container, takes a different ffmpeg codec path (`h264_nvenc`)
and a different device-mapping scheme (not `/dev/dri`). Supporting it
would mean a parallel codepath in `config.py`, a parallel set of
Dockerfile / compose changes, and runtime documentation for the
Container Toolkit. None of this is unreasonable, but the workload
already runs comfortably on VAAPI (when a GPU is present) or software
libx264 (when it isn't). A separate Nvidia codepath has not been worth
the extra surface area. PRs welcome if you have an Nvidia-only Frigate
host and want to wire it up.

## Limitations

- **Single camera / single stream** - this stack is designed around one
  doorbell publishing to one RTSP path. There is one FTP listener, one
  MediaMTX path, one OFFLINE card. Running multiple battery doorbells
  through it is not supported as-is: you would need a second instance
  of the whole stack (separate FTP port, separate MediaMTX path,
  separate compose project) per camera. No multi-tenant routing,
  per-camera FTP user mapping, or per-camera MediaMTX path selection
  exists in the code.
- **CPU or hardware acceleration required** - the default `reencode`
  pipeline decodes the camera's HEVC, scales if needed, and emits H.264
  at the configured output geometry so the splice with the OFFLINE card
  is exact. With `HWACCEL=vaapi` this offloads to an Intel iGPU or AMD
  GPU at near-zero CPU cost. With `HWACCEL=none` software libx264
  handles it on any modern x86 CPU, but it does cost real CPU during
  each clip - a low-power host that is already running Frigate on the
  same hardware may not have headroom. Plan to deploy on a machine
  with either a usable iGPU/GPU or CPU to spare.
- **Concurrent uploads** - there is no explicit coordination between
  overlapping uploads. If a second clip arrives while the first is
  still being streamed out, the new ingest spawns its own ffmpeg,
  which connects to the same MediaMTX path; MediaMTX evicts the older
  publisher and that ffmpeg subprocess exits on a broken pipe. The
  implementation is technically inelegant - we rely on MediaMTX's
  "newest publisher wins" semantics rather than serialising at the
  ingest layer - but the user-facing result, the newer motion event
  preempting the older one, is exactly what you would want anyway, so
  it is left as-is.
- **MediaMTX splice** - the looping OFFLINE card and the injected clip
  must share codec parameters for the splice to be seamless. Changing
  any encoding parameter therefore requires a container restart so the
  card is regenerated to match; see [The OFFLINE card](#the-offline-card).
- **Corrupt / aborted uploads** - a truncated upload makes ffmpeg log
  `partial file` / NAL errors and exit early. The stream simply reverts to
  the OFFLINE card.
- **Changing `FTP_PASS` after first run** - may work, but not reliably
  tested. The container reads the env at process start, so editing
  `FTP_PASS` in `.env` and restarting the container *should* pick up
  the new value, but there is some indication the change does not
  always propagate cleanly. If you change the password and uploads
  stop, the reliable fix is to fully recreate the ingest container:
  ```
  docker compose up -d --force-recreate reolink-ingest
  ```
  ...and reconfigure the camera's FTP credentials to match.
- **Firewall** - if anything sits between the camera and the Docker
  host (OPNsense, pfSense, ufw, iptables, the host's own firewall, a
  VLAN ACL, ...), allow TCP 21 and the passive-port range
  `PASV_MIN`-`PASV_MAX` from the camera to the host. FTP passive mode
  uses both the control port (21) and a dynamically-chosen data port in
  that range.

## License

Released under the [MIT License](LICENSE). See the `LICENSE` file for the
full text.

## Disclaimer

This project is an independent, unofficial integration. It is not
affiliated with, endorsed by, or supported by Reolink, Frigate,
MediaMTX, or any of their respective owners or contributors. "Reolink",
"Frigate", and "MediaMTX" are the property of their respective owners
and are referenced here purely for interoperability.

The software is provided "as is", without warranty of any kind. It
interacts with a network-connected camera and exposes an FTP server on
your LAN; you are responsible for understanding the security and
operational implications before deploying it. Running it in your own
environment is at your own risk - the author accepts no liability for
data loss, missed events, hardware damage, network exposure, or any
other direct or indirect consequence of using this code. If you use it,
review the source first and make sure you are comfortable with what it
does.
