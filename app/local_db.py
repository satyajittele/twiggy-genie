"""Starts the local Postgres (PGlite, runs on Node) that is used when DATABASE_URL is empty."""
import shutil
import socket
import subprocess

from .config import ROOT


class LocalDatabase:
    """`folder` keeps the data on disk. "memory://" gives a fresh database that is thrown away."""

    def __init__(self, folder: str):
        node = shutil.which("node")
        if not node or not (ROOT / "node_modules").exists():
            raise RuntimeError("Set DATABASE_URL, or install Node and run `npm install` to use the local database.")
        with socket.socket() as probe:  # ask the system for a free port
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self.process = subprocess.Popen(
            [node, str(ROOT / "local_db" / "server.mjs"), str(port), folder],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        if self.process.stdout.readline().strip() != "ready":
            raise RuntimeError("The local database did not start.")
        self.url = f"postgres://postgres:postgres@127.0.0.1:{port}/postgres?sslmode=disable"

    def stop(self):
        self.process.stdin.close()
        self.process.wait(timeout=10)
