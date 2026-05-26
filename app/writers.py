"""
File-like objects returned by IngestFS.open().

pyftpdlib's data channel writes to whatever open() returns, using only
.write(chunk), .close(), .closed, .name.

Mp4PipeWriter feeds an uploaded fragmented-mp4 into ffmpeg via a bounded
buffer drained by a feeder thread. The buffer is load-bearing: an FTP
upload over LAN arrives much faster than real time, while ffmpeg is
paced at real time (-re). Buffering decouples them so the FTP transfer
completes promptly - the camera is not held open for the duration of
the clip - without letting ingest run unboundedly far ahead of ffmpeg.
Two invariants govern the buffer:

  - BUFFER_MAX_BYTES caps it. When full, .write() blocks, TCP
    back-pressure reaches the camera, and the camera is throttled
    rather than the buffer growing without bound.
  - PREFILL_BYTES of data are accumulated before ffmpeg is spawned,
    giving ffmpeg slack so a later momentary gap in FTP supply does
    not immediately starve it.

See config.py for tuning these.

NullWriter discards bytes (non-mp4 uploads).
"""

import os
import logging
import threading
import subprocess

import config

log = logging.getLogger("writers")

_EOF = object()


class NullWriter:
    """Accepts and discards all bytes. Used for non-mp4 uploads."""

    def __init__(self, name):
        self.name = name
        self.closed = False
        self._n = 0

    def write(self, chunk):
        self._n += len(chunk)

    def close(self):
        if not self.closed:
            self.closed = True
            log.info("discarded %d bytes: %s", self._n, os.path.basename(self.name))


class Mp4PipeWriter:
    """Feeds an uploaded fragmented-mp4 into ffmpeg via a bounded buffer and
    a feeder thread."""

    def __init__(self, name):
        self.name = name
        self.closed = False
        self._received = 0
        self._buffered = 0

        self._chunks = []
        self._lock = threading.Lock()
        self._space = threading.Condition(self._lock)   # not full
        self._data = threading.Condition(self._lock)    # not empty

        self._proc = None
        self._feeder = None
        self._started = False
        self._aborted = False

    # --- FTP-thread side -------------------------------------------------

    def write(self, chunk):
        self._received += len(chunk)
        if self._aborted:
            return

        with self._lock:
            while (self._buffered + len(chunk) > config.BUFFER_MAX_BYTES
                   and self._chunks):
                self._space.wait()
            self._chunks.append(chunk)
            self._buffered += len(chunk)
            self._data.notify()
            wpct = 100.0 * self._buffered / config.BUFFER_MAX_BYTES
        log.debug("write: buffer %.1f%% (%d bytes)", wpct, self._buffered)

        if not self._started and self._buffered >= config.PREFILL_BYTES:
            self._start()

    def close(self):
        if self.closed:
            return
        self.closed = True

        if not self._started:
            log.debug("upload below pre-fill threshold, starting anyway: %s",
                     os.path.basename(self.name))
            self._start()

        with self._lock:
            self._chunks.append(_EOF)
            self._data.notify()

        log.info("upload complete, %d bytes received (streaming continues): %s",
                 self._received, os.path.basename(self.name))

    # --- internal --------------------------------------------------------

    def _start(self):
        self._started = True
        cmd = config.ffmpeg_command()
        log.info("spawn ffmpeg (buffered %d bytes): %s",
                 self._buffered, " ".join(cmd))
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=None,
        )
        self._feeder = threading.Thread(
            target=self._feed, name="ffmpeg-feeder", daemon=True
        )
        self._feeder.start()

    def _feed(self):
        stdin = self._proc.stdin
        while True:
            with self._lock:
                while not self._chunks:
                    self._data.wait()
                item = self._chunks.pop(0)
                if item is not _EOF:
                    self._buffered -= len(item)
                self._space.notify()
                pct = 100.0 * self._buffered / config.BUFFER_MAX_BYTES
                depth = self._buffered
            log.debug("feed: buffer %.1f%% (%d bytes)", pct, depth)

            if item is _EOF:
                break

            try:
                stdin.write(item)
            except BrokenPipeError:
                log.warning("ffmpeg pipe broken: %s", os.path.basename(self.name))
                self._aborted = True
                with self._lock:
                    self._chunks.clear()
                    self._buffered = 0
                    self._space.notify_all()
                break

        try:
            if stdin and not stdin.closed:
                stdin.close()
        except BrokenPipeError:
            pass

        try:
            rc = self._proc.wait(timeout=config.FFMPEG_EXIT_TIMEOUT)
            log.info("ffmpeg exit rc=%s: %s", rc, os.path.basename(self.name))
        except subprocess.TimeoutExpired:
            log.warning("ffmpeg did not exit in %ss, killing",
                        config.FFMPEG_EXIT_TIMEOUT)
            self._proc.kill()
            self._proc.wait()
