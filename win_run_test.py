"""Tes beban lengkap di Windows tanpa Docker: API dan Locust di core terpisah.

Menjalankan semuanya dalam satu perintah dan memastikan generator beban tidak
pernah merebut CPU dari service yang sedang diukur - kesalahan yang membuat
seluruh investigasi di server kantor berputar-putar. Di laptop 16 core:
API mendapat core 0-7, Locust mendapat core 8-15, dan keduanya tidak pernah
bertemu.

    python win_make_snapshot.py          # sekali saja, ~1-2 menit
    python win_run_test.py               # 2500 user, ramp 100/detik, 120 detik

    python win_run_test.py --users 500 --run-time 60s
    python win_run_test.py --api-workers 4 --locust-workers 4

Butuh: pip install uvicorn fastapi orjson numpy pyyaml pydantic locust httptools psutil

httptools dan psutil bukan sekadar pelengkap. Tanpa httptools, uvicorn memakai
parser HTTP pure-Python dan yang terukur jadi parser itu. Tanpa psutil, core
tidak bisa dipisah dan Locust akan berebut CPU dengan API.
"""

from __future__ import annotations

import argparse
import csv
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import List

from win_serve_api import HTTP_IMPL

RESULTS = Path("results")


def spawn(cmd: List[str], cores: List[int], env: dict) -> subprocess.Popen:
    p = subprocess.Popen(cmd, env=env)
    if cores:
        try:
            import psutil
            psutil.Process(p.pid).cpu_affinity(cores)
        except Exception:
            pass
    return p


def summarise(prefix: Path) -> None:
    stats = prefix.with_name(prefix.name + "_stats.csv")
    if not stats.is_file():
        print(f"  (tidak ada {stats}; lihat keluaran locust di atas)")
        return
    with open(stats, newline="") as f:
        rows = [r for r in csv.DictReader(f)]
    agg = next((r for r in rows if r.get("Name") == "Aggregated"), None)
    if agg is None:
        return
    get = lambda *names: next((agg[n] for n in names if n in agg), "?")
    print()
    print("  HASIL")
    print(f"    request        : {get('Request Count')}  "
          f"gagal {get('Failure Count')}")
    print(f"    throughput     : {float(get('Requests/s')):.0f} rps")
    print(f"    rata-rata      : {float(get('Average Response Time')):.1f} ms")
    print(f"    median         : {float(get('Median Response Time')):.1f} ms")
    print(f"    p95            : {get('95%')} ms")
    print(f"    p99            : {get('99%')} ms")
    print(f"    maksimum       : {float(get('Max Response Time')):.1f} ms")


def wait_api(ports: List[int], timeout: float) -> bool:
    """Tunggu semua worker siap, tapi jangan menunggu kegagalan.

    Membangun snapshot dari 30 juta baris memang lama, jadi timeout-nya
    panjang. Tapi kalau konfigurasi Postgres salah, menunggu satu jam tidak
    ada gunanya: /status baru bisa dijawab setelah startup selesai, dan kalau
    saat itu `last_error` terisi berarti refresh sudah gagal - tidak akan
    membaik dengan ditunggu.
    """
    import json
    import urllib.error
    import urllib.request

    def probe(port: int, path: str):
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}{path}", timeout=5) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.load(e)
            except Exception:
                return e.code, None
        except (urllib.error.URLError, OSError, ValueError):
            return None, None

    deadline = time.time() + timeout
    t0 = time.time()
    last_note = 0.0
    while time.time() < deadline:
        pending = [p for p in ports if probe(p, "/health/ready")[0] != 200]
        if not pending:
            return True

        # Sudah menjawab tapi belum siap -> startup selesai, jadi last_error
        # (kalau ada) sudah final.
        for p in pending:
            code, body = probe(p, "/status")
            if code == 200 and body and body.get("last_error"):
                print(f"\n  port {p} gagal memuat snapshot:")
                print(f"    {body['last_error']}")
                print("\n  Cek koneksi database:")
                print("    configs/pg_db_conf.yaml, atau environment")
                print("    PG_HOST PG_PORT PG_USER PG_PASSWORD PG_DATABASE PG_SCHEMA")
                print("\n  Atau jalankan tanpa database:")
                print("    python win_make_snapshot.py")
                print("    python win_run_test.py --source synthetic")
                return False

        waited = time.time() - t0
        if waited - last_note >= 30:
            last_note = waited
            print(f"  masih membangun/memuat... {waited:.0f} detik, "
                  f"{len(ports) - len(pending)}/{len(ports)} siap", flush=True)
        time.sleep(3)
    print(f"\n  TIMEOUT setelah {timeout:.0f} detik")
    return False


def server_side(ports: List[int]) -> None:
    """Histogram yang diukur DI DALAM service, per worker."""
    import json
    import urllib.request
    print()
    print("  SISI SERVER (dari /status, tiap worker punya port sendiri)")
    print(f"    {'port':>6} {'served':>10} {'p99_ms':>8} {'lag_avg':>9} "
          f"{'lag_max':>9} {'shed':>6}")
    for p in ports:
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{p}/status", timeout=10) as r:
                d = json.load(r)
        except Exception as exc:
            print(f"    {p:>6}  tidak terbaca: {exc}")
            continue
        lat, adm, el = d["latency"], d["admission"], d.get("event_loop", {})
        print(f"    {p:>6} {adm['served']:>10} {str(lat.get('p99_ms')):>8} "
              f"{str(el.get('avg_ms')):>9} {str(el.get('max_ms')):>9} "
              f"{adm['shed']:>6}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--api-workers", type=int, default=8)
    ap.add_argument("--locust-workers", type=int, default=8)
    ap.add_argument("--users", type=int, default=2500)
    ap.add_argument("--spawn-rate", type=int, default=100)
    ap.add_argument("--run-time", default="120s")
    ap.add_argument("--payload", type=int, default=10)
    ap.add_argument("--first-port", type=int, default=8001)
    ap.add_argument("--source", choices=("postgres", "synthetic"),
                    default="postgres",
                    help="postgres = jalur produksi sesungguhnya (default); "
                         "synthetic = snapshot lokal, tanpa database")
    ap.add_argument("--snapshot", default=r".\win_snapshot\v_win_1",
                    help="hanya untuk --source synthetic")
    ap.add_argument("--snapshot-dir", default=r".\win_snapshot",
                    help="tempat propensity_api menulis snapshot-nya")
    a = ap.parse_args()

    if a.source == "synthetic":
        app = "win_app:app"
        if not (Path(a.snapshot) / "meta.json").is_file():
            print(f"Snapshot tidak ada di {a.snapshot}")
            print("Jalankan dulu:  python win_make_snapshot.py")
            return 1
        ready_timeout = 600.0
    else:
        app = "propensity_api:app"
        # Membangun snapshot dari 30 juta baris memakan waktu beberapa menit;
        # satu worker membangun sambil yang lain menunggu di balik lock.
        ready_timeout = 3600.0

    ncpu = os.cpu_count() or 1
    api_cores = list(range(a.api_workers))
    locust_cores = list(range(a.api_workers, a.api_workers + a.locust_workers))
    if locust_cores and locust_cores[-1] >= ncpu:
        print(f"PERINGATAN: butuh {a.api_workers + a.locust_workers} core, "
              f"mesin ini punya {ncpu}.")
        print("            API dan Locust akan berebut CPU dan angkanya tidak")
        print("            bisa dipercaya. Kecilkan --api-workers/--locust-workers.")

    ports = [a.first_port + i for i in range(a.api_workers)]
    RESULTS.mkdir(exist_ok=True)
    prefix = RESULTS / "win"

    print("=" * 62)
    print(f" API    : {a.api_workers} proses, port {ports[0]}-{ports[-1]}, "
          f"core {api_cores[0]}-{api_cores[-1]}, http={HTTP_IMPL}")
    print(f" Locust : {a.locust_workers} worker, core "
          f"{locust_cores[0]}-{locust_cores[-1]}")
    print(f" Beban  : {a.users} user, ramp {a.spawn_rate}/detik, {a.run_time}, "
          f"payload {a.payload}")
    print(f" Data   : {a.source}" + (f"  (PG_HOST={os.getenv('PG_HOST', 'dari configs/pg_db_conf.yaml')})"
                                     if a.source == "postgres" else ""))
    print("=" * 62)

    base = os.environ.copy()
    base["WIN_SNAPSHOT"] = a.snapshot
    # Default snapshot_dir adalah /tmp, yang di Windows jadi C:\tmp. Diarahkan
    # ke folder proyek supaya jelas di mana file-nya dan mudah dihapus.
    base.setdefault("API_SNAPSHOT_DIR", a.snapshot_dir)
    base["PYTHONUNBUFFERED"] = "1"
    # Satu baris log per request memakan 20-30% throughput pada request
    # sekecil ini, dan menenggelamkan hasilnya di layar. Bisa ditimpa dari
    # luar kalau memang sedang menelusuri request tertentu.
    base.setdefault("API_ACCESS_LOG", "false")
    base.setdefault("API_LOG_LEVEL", "WARNING")

    api = []
    for i, port in enumerate(ports):
        api.append(spawn([
            sys.executable, "win_serve_api.py", "--worker",
            "--port", str(port), "--core", str(api_cores[i]),
            "--snapshot", a.snapshot, "--app", app,
        ], [], base))

    locust_procs = []
    try:
        if a.source == "postgres":
            print("\nmembangun snapshot dari Postgres lalu memuatnya.")
            print("Pada 10 juta nasabah ini bisa beberapa menit; satu worker")
            print("membangun sambil yang lain menunggu di balik lock.")
        else:
            print("\nmemuat snapshot di tiap worker...")
        if not wait_api(ports, timeout=ready_timeout):
            print("ADA WORKER YANG TIDAK PERNAH SIAP")
            return 1
        print(f"semua {a.api_workers} worker siap\n")

        lenv = base.copy()
        lenv.update({
            "API_PORTS": ",".join(str(p) for p in ports),
            "PAYLOAD": str(a.payload),
            "MAX_CUST_ID": os.getenv("MAX_CUST_ID", "10000000"),
            "PYGROUP_IDS": os.getenv("PYGROUP_IDS", "1,2,3"),
        })

        master = spawn([
            sys.executable, "-m", "locust", "-f", "win_locustfile.py",
            "--master", "--expect-workers", str(a.locust_workers),
            "--headless", "-u", str(a.users), "-r", str(a.spawn_rate),
            "-t", a.run_time, "--csv", str(prefix), "--only-summary",
        ], locust_cores, lenv)
        locust_procs.append(master)

        for i in range(a.locust_workers):
            locust_procs.append(spawn([
                sys.executable, "-m", "locust", "-f", "win_locustfile.py",
                "--worker", "--master-host", "127.0.0.1",
            ], [locust_cores[i]] if i < len(locust_cores) else [], lenv))

        master.wait()
        summarise(prefix)
        server_side(ports)

        print()
        print("  CARA BACA")
        print("    p95 di bawah 100 ms  -> API memenuhi requirement di mesin ini")
        print("    p99 server jauh lebih kecil dari p95 Locust -> waktunya habis")
        print("       di luar handler; bandingkan dengan angka server kantor")
        print(f"\n  CSV lengkap: {prefix}_stats.csv")

    except KeyboardInterrupt:
        print("\ndihentikan")
    finally:
        for p in locust_procs + api:
            if p.poll() is None:
                p.terminate()
        for p in locust_procs + api:
            try:
                p.wait(timeout=15)
            except subprocess.TimeoutExpired:
                p.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
