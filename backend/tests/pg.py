"""A throwaway PostgreSQL for tests: ``TEST_POSTGRES_URL`` if set (CI service), else a temporary
cluster started with the local PostgreSQL binaries (as the ``postgres`` user when run as root).
Tests marked ``postgres`` skip when neither is available."""

from __future__ import annotations

import glob
import os
import shutil
import socket
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager


def _bin(name: str) -> str | None:
    found = shutil.which(name) or next(
        iter(sorted(glob.glob(f"/usr/lib/postgresql/*/bin/{name}"))[::-1]), None
    )
    return found


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextmanager
def postgres_url() -> Iterator[str | None]:
    """Yield a connection URL to an empty database, or None if Postgres is unavailable."""
    if os.environ.get("TEST_POSTGRES_URL"):
        yield os.environ["TEST_POSTGRES_URL"]
        return
    initdb, pg_ctl = _bin("initdb"), _bin("pg_ctl")
    if not (initdb and pg_ctl):
        yield None
        return
    root = os.geteuid() == 0
    prefix = ["runuser", "-u", "postgres", "--"] if root else []
    d = tempfile.mkdtemp(prefix="pgtest-")
    os.chmod(d, 0o777)
    data = os.path.join(d, "data")
    port = _free_port()
    try:
        subprocess.run(
            [*prefix, initdb, "-D", data, "-U", "test", "--auth=trust", "-E", "UTF8"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                *prefix,
                pg_ctl,
                "-D",
                data,
                "-o",
                f"-p {port} -k {d} -h 127.0.0.1",
                "-l",
                os.path.join(d, "log"),
                "-w",
                "start",
            ],
            check=True,
            capture_output=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        shutil.rmtree(d, ignore_errors=True)
        yield None
        return
    try:
        url = f"postgresql+psycopg://test@127.0.0.1:{port}/postgres"
        deadline = time.time() + 10
        import psycopg

        while True:
            try:
                psycopg.connect(f"host=127.0.0.1 port={port} user=test dbname=postgres").close()
                break
            except psycopg.OperationalError:
                if time.time() > deadline:
                    raise
                time.sleep(0.2)
        yield url
    finally:
        subprocess.run(
            [*prefix, pg_ctl, "-D", data, "-m", "immediate", "stop"], capture_output=True
        )
        shutil.rmtree(d, ignore_errors=True)
