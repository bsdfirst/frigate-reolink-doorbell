"""
Virtual filesystem for the Reolink ingest FTP server.

The camera uploads by: MKD dated directories, then STOR files into them.
Nothing is ever written to a real disk. This AbstractedFS subclass:

  - fakes every directory as existing (so MKD / CWD / dir checks pass),
  - on STOR of an .mp4 returns a pipe writer that feeds ffmpeg,
  - on STOR of anything else returns a sink that discards bytes.

Only the methods pyftpdlib actually calls on the STOR path are overridden.
Confirmed against pyftpdlib source (handlers/ftp/data.py, filesystems.py):
the data channel touches .write(), .close(), .closed, .name on the file
object, and isdir/isfile/lexists/mkdir/chdir on the FS.
"""

import os
import logging

from pyftpdlib.filesystems import AbstractedFS

from writers import Mp4PipeWriter, NullWriter

log = logging.getLogger("vfs")


class IngestFS(AbstractedFS):
    # --- file open: the core intercept -----------------------------------

    def open(self, filename, mode):
        # Reads should not happen (camera only uploads); if they do, deny.
        if "r" in mode and "+" not in mode:
            raise OSError("reads not supported on ingest server")

        name = os.path.basename(filename)
        if name.lower().endswith(".mp4"):
            log.info("STOR mp4 -> ffmpeg pipe: %s", name)
            return Mp4PipeWriter(filename)

        log.info("STOR discard (%s): %s", _ext(name), name)
        return NullWriter(filename)

    # --- directory illusion ----------------------------------------------
    # The camera creates dated dirs (MKD) and CWDs into them. Nothing is on
    # disk, so every directory must appear to exist and every MKD succeed.

    def mkdir(self, path):
        return  # pretend success, create nothing

    def chdir(self, path):
        # Update the virtual cwd without touching a real filesystem.
        self.cwd = self.fs2ftp(path)

    def isdir(self, path):
        return True  # every path is a directory as far as the camera knows

    def isfile(self, path):
        return False

    def islink(self, path):
        return False

    def lexists(self, path):
        return True

    def listdir(self, path):
        return []

    def rmdir(self, path):
        return

    def remove(self, path):
        return

    def getsize(self, path):
        return 0

    def getmtime(self, path):
        return 0.0

    def realpath(self, path):
        return path

    def stat(self, path):
        # Minimal stat result; some clients probe this. Report a directory.
        return os.stat_result((0o040755, 0, 0, 1, 0, 0, 0, 0, 0, 0))

    lstat = stat


def _ext(name):
    dot = name.rfind(".")
    return name[dot:] if dot != -1 else "no-ext"
