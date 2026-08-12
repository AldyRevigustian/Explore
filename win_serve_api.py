"""Jalankan API di Windows tanpa Docker: satu proses per core, satu port per proses.

Tiga hal di Windows yang membuat serve.py tidak bisa dipakai apa adanya, dan
cara masing-masing ditangani di sini:

1. uvloop tidak ada di Windows. Dipakai event loop asyncio bawaan.

2. SO_REUSEPORT tidak ada di Windows, jadi worker tidak bisa berbagi satu
   socket listen seperti di Linux. Solusinya bukan mengakali itu, melainkan
   memberi tiap worker PORT-nya sendiri (8001, 8002, ...). Generator beban
   menyebar ke semua port. Hasilnya justru lebih bersih: tidak ada balapan
   accept() sama sekali, jadi ketimpangan pembagian koneksi - yang sempat jadi
   tersangka di Linux - tidak mungkin terjadi di sini.

3. SelectorEventLoop di Windows memakai select(), yang mentok di 512 socket
   dan melambat seiring jumlah koneksi. ProactorEventLoop memakai IOCP dan
   tidak punya batas itu. Uvicorn di beberapa versi memasang Selector sendiri,
   jadi policy diset eksplisit di sini lalu uvicorn dijalankan dengan
   loop="none" supaya ia tidak menimpanya.

    python win_serve_api.py                 # 8 proses, port 8001-8008, core 0-7
    python win_serve_api.py --workers 4 --first-core 0 --port 8001

Hentikan dengan Ctrl+C. Biasanya dipanggil win_run_test.py, tapi bisa berdiri
sendiri kalau ingin membebani manual.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import List

# Dipilih sekali, dipakai semua worker. httptools punya wheel Windows; kalau
# tidak ada, uvicorn jatuh ke h11 yang pure-Python dan jauh lebih lambat -
# cukup untuk jalan, tapi angkanya tidak layak dibandingkan.
try:
    import httptools  # noqa: F401
    HTTP_IMPL = "httptools"
except ImportError:
    HTTP_IMPL = "h11"


def pin(core: int) -> str:
    """Kunci proses ini ke satu core. Mengembalikan keterangan untuk log."""
    if core < 0:
        return "tanpa pinning"
    try:
        import psutil
        psutil.Process().cpu_affinity([core])
        return f"core {core}"
    except ImportError:
        return "tanpa pinning (psutil belum terpasang)"
    except Exception as exc:
        return f"pinning gagal ({exc})"


def run_worker(port: int, core: int, snapshot: str, app: str) -> int:
    import uvicorn

    os.environ["WIN_SNAPSHOT"] = snapshot
    # Access log per request memakan 20-30% throughput pada request sekecil
    # ini. Bisa ditimpa dari luar kalau sedang menelusuri request tertentu.
    os.environ.setdefault("API_ACCESS_LOG", "false")
    os.environ.setdefault("API_LOG_LEVEL", "WARNING")
    where = pin(core)

    if sys.platform == "win32":
        # Harus sebelum server dibuat, dan uvicorn dijalankan dengan
        # loop="none" di bawah supaya policy ini yang terpakai.
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

    print(f"[worker] port {port}  {where}  http={HTTP_IMPL}  app={app}", flush=True)

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        loop="none",              # policy sudah diset di atas
        http=HTTP_IMPL,
        access_log=False,
        log_level=os.getenv("UVICORN_LOG_LEVEL", "warning"),
        backlog=4096,
        timeout_keep_alive=30,
    )
    server = uvicorn.Server(config)
    asyncio.run(server.serve())
    return 0


def wait_ready(ports: List[int], timeout: float = 600.0) -> bool:
    """Snapshot 10 juta nasabah butuh waktu untuk dimuat dan dipanaskan."""
    deadline = time.time() + timeout
    pending = list(ports)
    while pending and time.time() < deadline:
        still = []
        for p in pending:
            try:
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{p}/health/ready", timeout=5) as r:
                    if r.status != 200:
                        still.append(p)
            except (urllib.error.URLError, OSError):
                still.append(p)
        if still and still != pending:
            print(f"  siap: {len(ports) - len(still)}/{len(ports)}", flush=True)
        pending = still
        if pending:
            time.sleep(2)
    return not pending


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--port", type=int, default=8001, help="port pertama")
    ap.add_argument("--first-core", type=int, default=0)
    ap.add_argument("--snapshot", default=r".\win_snapshot\v_win_1",
                    help="hanya dipakai --app win_app:app")
    ap.add_argument("--app", default="propensity_api:app",
                    help="propensity_api:app (Postgres, default) "
                         "atau win_app:app (snapshot sintetis)")
    ap.add_argument("--worker", action="store_true", help="internal")
    ap.add_argument("--core", type=int, default=-1, help="internal")
    a = ap.parse_args()

    if a.worker:
        return run_worker(a.port, a.core, a.snapshot, a.app)

    ports = [a.port + i for i in range(a.workers)]
    print(f"menjalankan {a.workers} proses API pada port {ports[0]}-{ports[-1]}, "
          f"core {a.first_core}-{a.first_core + a.workers - 1}, app={a.app}")
    if HTTP_IMPL == "h11":
        print("  PERINGATAN: httptools tidak ada, memakai h11 (pure Python).")
        print("              pip install httptools  -- tanpa itu angkanya")
        print("              mengukur parser HTTP, bukan API-nya.")

    procs = []
    for i, port in enumerate(ports):
        procs.append(subprocess.Popen([
            sys.executable, os.path.abspath(__file__), "--worker",
            "--port", str(port), "--core", str(a.first_core + i),
            "--snapshot", a.snapshot, "--app", a.app,
        ]))

    try:
        if not wait_ready(ports):
            print("ADA WORKER YANG TIDAK PERNAH SIAP - lihat pesan di atas")
            raise SystemExit(1)
        print(f"semua {a.workers} worker siap di {ports[0]}-{ports[-1]}")
        for p in procs:
            p.wait()
    except KeyboardInterrupt:
        print("\nmenghentikan...")
    finally:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
