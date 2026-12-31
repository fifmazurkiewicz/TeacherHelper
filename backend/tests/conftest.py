import shutil
import subprocess
import tempfile

import pytest


@pytest.fixture(scope="module")
def postgres():
    if not shutil.which("initdb") or not shutil.which("pg_ctl"):
        pytest.skip("local PostgreSQL binaries required")
    with tempfile.TemporaryDirectory(dir="/tmp") as root:
        subprocess.run(["initdb", "-D", root, "-A", "trust", "-E", "UTF8"], check=True)
        subprocess.run(["pg_ctl", "-D", root, "-l", root + "/log", "-o", f"-h '' -k {root}", "start"], check=True)
        try:
            yield f"postgresql+asyncpg:///postgres?host={root}"
        finally:
            subprocess.run(["pg_ctl", "-D", root, "stop"], check=True)
