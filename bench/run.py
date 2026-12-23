"""Launch an isolated local server and test it. Run from project root."""
import os
import subprocess
import shutil
import zipfile
import sys
import time
from pathlib import Path
from urllib.request import urlopen

root = Path(__file__).resolve().parents[1]
backend = root / "backend"
tmp = backend / ".tmp"
tmp.mkdir(exist_ok=True)
label = sys.argv[1]
assert label in ("before", "after", "demo")
work = tmp / "baseline" / "backend" if label == "before" else backend
if label == "before":
    archive = tmp / "base.zip"
    subprocess.run(["git", "archive", "-o", str(archive), "b2b7bbf", "backend"], check=True, cwd=root)
    with zipfile.ZipFile(archive) as source:
        source.extractall(work.parent)
    shutil.copyfile(backend / "sandbox_server.py", work / "sandbox_server.py")
with (tmp / (label + ".log")).open("w") as log:
    server = subprocess.Popen([sys.executable, str(work / "sandbox_server.py")],
                              cwd=work, stdout=log, stderr=log,
                              env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(work), str(tmp / "ml-check")])))
    try:
        for _ in range(60):
            if server.poll() is not None:
                raise RuntimeError("Server failed to start, see " + log.name)
            try:
                urlopen("http://127.0.0.1:5086/health", timeout=1).read()
                break
            except OSError:
                time.sleep(.5)
        for path in ("ml/v2/recommend/42", "products", "products/B00Z9TLVK0/similar"):
            assert urlopen("http://127.0.0.1:5086/api/" + path, timeout=40).read() != b"[]\\n"
        command = ["bench/demo.py"] if label == "demo" else [
            "-m", "locust", "-f", "bench/locustfile.py", "--headless", "-u", "20", "-r", "5",
            "-t", "25s", "--only-summary", "--csv", str(tmp / label)]
        subprocess.run([sys.executable, *command], check=True, cwd=root,
                       env=dict(os.environ, PYTHONPATH=str(tmp / "ui-check")))
    finally:
        server.terminate()
        server.wait()
