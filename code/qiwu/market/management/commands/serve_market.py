import logging
from threading import Event, Thread

from django.contrib.staticfiles.management.commands.runserver import (
    Command as Runserver,
)
from django.core.servers.basehttp import WSGIServer
from django.db import DatabaseError, connections

from qiwu.market.events import archive_failed_audits
from qiwu.market.reservations import expire_due_reservations

SCAN_INTERVAL_SECONDS = 15
logger = logging.getLogger(__name__)


class MarketplaceServer(WSGIServer):
    # Queue a classroom search wave while the server accepts new connections.
    request_queue_size = 128


class Command(Runserver):
    help = "Start the local marketplace and scan for expired reservations."
    server_cls = MarketplaceServer

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.stop_expiry = Event()

    def inner_run(self, *args, **options):
        if self.stop_expiry.is_set():
            self.stop_expiry = Event()
        try:
            return super().inner_run(*args, **options)
        finally:
            self.stop_expiry.set()

    def on_bind(self, server_port):
        # Only the bound server process scans, including when autoreload is enabled.
        self.scan_expired()
        super().on_bind(server_port)
        # A scan may finish after the next run starts. Keep its original stop signal.
        Thread(
            target=self.expiry_loop, args=(self.stop_expiry,), name="reservation-expiry", daemon=True
        ).start()

    def expiry_loop(self, stop_event):
        while not stop_event.wait(SCAN_INTERVAL_SECONDS):
            self.scan_expired()

    def scan_expired(self):
        try:
            expired, failed = expire_due_reservations()
            if expired:
                self.stdout.write(f"已处理 {expired} 笔到期预约。")
            if failed:
                self.stderr.write(f"{failed} 笔到期预约将在下一轮重试。")
            archived = archive_failed_audits()
            if archived:
                self.stdout.write(f"已归档 {archived} 条备用审计。")
        except DatabaseError:
            logger.exception("Expiry scan could not read the database")
        finally:
            connections.close_all()
