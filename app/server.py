"""
Reolink ingest FTP server.

A threaded FTP server whose virtual filesystem streams uploaded fragmented
mp4 clips straight into ffmpeg (and on to MediaMTX over RTSP), discarding
everything else. Nothing is written to disk.

ThreadedFTPServer is used deliberately: pyftpdlib's default server runs a
single async ioloop, and a blocking write into ffmpeg's stdin pipe (if
ffmpeg consumes slower than the upload) would stall every connection. With
the threaded server a blocking write only stalls that one transfer.
"""

import logging
import sys

from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.servers import ThreadedFTPServer

import config
from vfs import IngestFS

from offline import ensure_offline_card

logging.basicConfig(
    level=getattr(logging, config.LOGLEVEL, logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("main")


def build_server():
    authorizer = DummyAuthorizer()
    # The "home directory" is irrelevant - IngestFS never touches disk - but
    # pyftpdlib requires a path. perm "elradfmwMT" grants write/make-dir so
    # STOR and MKD are accepted; the FS subclass makes them no-ops.
    authorizer.add_user(
        config.FTP_USER, config.FTP_PASS, homedir="/", perm="elradfmwMT"
    )

    handler = FTPHandler
    handler.authorizer = authorizer
    handler.abstracted_fs = IngestFS
    handler.passive_ports = range(config.PASV_MIN, config.PASV_MAX + 1)
    if config.MASQUERADE:
        handler.masquerade_address = config.MASQUERADE
    handler.banner = "reolink-ingest ready"

    server = ThreadedFTPServer(("0.0.0.0", config.FTP_PORT), handler)
    return server


def main():
    log.info("encode mode=%s hwaccel=%s rtsp=%s",
             config.ENCODE_MODE, config.HWACCEL, config.RTSP_URL)
    log.info("ftp user=%s port=%d passive=%d-%d",
             config.FTP_USER, config.FTP_PORT, config.PASV_MIN, config.PASV_MAX)
    ensure_offline_card()
    server = build_server()
    log.info("listening")
    server.serve_forever()


if __name__ == "__main__":
    main()
