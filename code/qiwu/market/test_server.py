from threading import Event, Thread, current_thread
from unittest.mock import patch

from django.test import SimpleTestCase

from .management.commands import serve_market


class ExpiryWorkerTests(SimpleTestCase):
    def test_restart_keeps_the_previous_worker_stopped(self):
        command = serve_market.Command()
        workers = []
        first_scanning = Event()
        release_first = Event()
        second_scanned = Event()

        def scan():
            if workers and current_thread() is workers[0]:
                # The first scan spans shutdown and the next server startup.
                first_scanning.set()
                release_first.wait(5)
            elif len(workers) == 2 and current_thread() is workers[1]:
                second_scanned.set()

        def make_worker(**kwargs):
            worker = Thread(**kwargs)
            workers.append(worker)
            return worker

        def simulate_server(server):
            server.on_bind(8000)
            if len(workers) == 1:
                self.assertTrue(first_scanning.wait(2), "first worker did not start")
            else:
                release_first.set()
                self.assertTrue(second_scanned.wait(2), "new worker did not scan")
                workers[0].join(1)
                self.assertFalse(workers[0].is_alive(), "old worker adopted the new stop event")

        with (
            patch.object(serve_market.Runserver, "inner_run", simulate_server),
            patch.object(serve_market.Runserver, "on_bind"),
            patch.object(serve_market, "Thread", make_worker),
            patch.object(serve_market, "SCAN_INTERVAL_SECONDS", 0.01),
            patch.object(command, "scan_expired", scan),
        ):
            try:
                command.inner_run()
                command.inner_run()
            finally:
                release_first.set()
                for worker in workers:
                    worker.join(2)
        self.assertEqual(len(workers), 2)
        self.assertFalse(any(worker.is_alive() for worker in workers))
