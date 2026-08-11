#!/usr/bin/env bash
# =========================================================================
# Diagnostik kemampuan mesin — kenapa server kantor jauh lebih lambat
# =========================================================================
#
# SATU file, read-only, tidak mengubah apa pun. Jalankan di server kantor
# DAN di laptop, lalu bandingkan kedua outputnya berdampingan.
#
#   bash cek_kemampuan_server.sh 2>&1 | tee hasil_$(hostname).txt
#
# Butuh: container propensity-api sedang jalan (default; ganti lewat
# CONTAINER=nama). Tidak perlu k6 atau beban apa pun — skrip ini membuat
# bebannya sendiri.
#
# Angka pembanding dari laptop yang sehat ada di HASIL_LAPTOP.md.
#
# Yang diukur, dan kenapa:
#
#   BAGIAN 1  identitas & konfigurasi   - termasuk cpu.stat, cpuset.effective,
#                                         docker inspect quota/period/shares,
#                                         systemd-detect-virt
#   BAGIAN 2  kecepatan 1 core          - CPU server mungkin memang lebih pelan
#                                         per-core (Xeon 2,2 GHz vs i9 4,9 GHz
#                                         itu bisa 2-3x sendiri)
#   BAGIAN 3  SKALA MULTI-CORE          - INI YANG PALING MENJAWAB. Mengukur
#                                         berapa core yang BENAR-BENAR didapat
#                                         container, lewat usage_usec cgroup.
#                                         Kuota bilang 4; kalau yang terukur
#                                         1,0 maka "docker stats tidak pernah
#                                         tembus 100%" langsung terjelaskan.
#   BAGIAN 4  throttling saat dibebani  - cpu.stat sebelum/sesudah tiap level
#   BAGIAN 5  jitter penjadwalan        - seberapa telat proses dibangunkan.
#                                         Tanpa HTTP, tanpa aplikasi. Ini
#                                         padanan langsung "event loop lag
#                                         8,2 detik" tapi terisolasi.
#   BAGIAN 6  memori & steal time       - vmstat kolom st dan r, swap
#   BAGIAN 7  bandwidth memori          - gather acak numpy; kerja snapshot
#                                         itu memory-bound, bukan compute-bound
# =========================================================================

C=${CONTAINER:-propensity-api}

# Image untuk melihat /proc kernel host (butuh busybox sh + awk + free, semuanya
# ada di basis Alpine). Dipakai hanya membaca, tidak menjalankan Python.
PROBE_IMAGE=${PROBE_IMAGE:-python:3.11-alpine}

hr()  { printf '\n%s\n' "------------------------------------------------------------"; }
sec() { hr; printf '## %s\n' "$1"; hr; }

printf '=============================================================\n'
printf ' DIAGNOSTIK KEMAMPUAN MESIN\n'
printf ' host      : %s\n' "$(hostname 2>/dev/null)"
printf ' tanggal   : %s\n' "$(date 2>/dev/null)"
printf ' container : %s\n' "$C"
printf '=============================================================\n'

if ! docker inspect "$C" >/dev/null 2>&1; then
  echo "FATAL: container '$C' tidak ditemukan/tidak jalan."
  echo "       jalankan dulu: docker compose up -d api"
  echo "       atau set: CONTAINER=nama bash $0"
  exit 1
fi

# =========================================================================
sec "BAGIAN 1 — IDENTITAS & KONFIGURASI"
# =========================================================================

echo "[1.1] CPU host"
nproc 2>/dev/null | sed 's/^/  nproc = /'
lscpu 2>/dev/null | grep -E 'Model name|^CPU\(s\)|Thread\(s\) per|Core\(s\) per|Socket\(s\)|CPU max MHz|CPU min MHz|^CPU MHz|L3 cache|Hypervisor|Virtualization' | sed 's/^/  /'
grep -m1 'model name' /proc/cpuinfo 2>/dev/null | sed 's/^/  /'

echo
echo "[1.2] Mesin ini VM atau fisik?"
# Kalau hasilnya vmware/kvm/microsoft/xen dsb, hypervisor bisa mencuri CPU
# tanpa terhitung sebagai CPU tamu -> lihat kolom st di bagian 6.
if command -v systemd-detect-virt >/dev/null 2>&1; then
  printf '  systemd-detect-virt = %s\n' "$(systemd-detect-virt 2>&1)"
else
  echo "  systemd-detect-virt: tidak tersedia"
  grep -qi hypervisor /proc/cpuinfo 2>/dev/null \
    && echo "  (flag 'hypervisor' ADA di /proc/cpuinfo -> kemungkinan besar VM)" \
    || echo "  (flag 'hypervisor' tidak ada -> kemungkinan bare metal)"
fi
[ -r /sys/class/dmi/id/product_name ] && printf '  product_name = %s\n' "$(cat /sys/class/dmi/id/product_name 2>/dev/null)"
[ -r /sys/class/dmi/id/sys_vendor ]   && printf '  sys_vendor   = %s\n' "$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null)"
printf '  kernel = %s\n' "$(uname -r 2>/dev/null)"

echo
echo "[1.3] Docker daemon"
docker info --format '  NCPU={{.NCPU}}  MemTotal={{.MemTotal}}  OSType={{.OSType}}  Kernel={{.KernelVersion}}  Driver={{.Driver}}  Runtime={{.DefaultRuntime}}' 2>&1
docker version --format '  Server={{.Server.Version}}' 2>&1

echo
echo "[1.4] Batas CPU container — konfigurasi Docker"
docker inspect "$C" --format \
  '  quota={{.HostConfig.CpuQuota}} period={{.HostConfig.CpuPeriod}} nanocpus={{.HostConfig.NanoCpus}} cpuset={{.HostConfig.CpusetCpus}} shares={{.HostConfig.CpuShares}} cpusetmems={{.HostConfig.CpusetMems}}' 2>&1
docker inspect "$C" --format \
  '  memlimit={{.HostConfig.Memory}} memswap={{.HostConfig.MemorySwap}} oomkilled={{.State.OOMKilled}} restarts={{.RestartCount}}' 2>&1

echo
echo "[1.5] Batas CPU container — dilihat dari DALAM cgroup"
echo "  nproc di dalam container:"
docker exec "$C" nproc 2>&1 | sed 's/^/    /'
echo "  cpu.max (quota period, mikrodetik; 400000 100000 = 4 core):"
docker exec "$C" sh -c 'cat /sys/fs/cgroup/cpu.max 2>/dev/null \
  || { printf "quota="; cat /sys/fs/cgroup/cpu/cpu.cfs_quota_us; printf "period="; cat /sys/fs/cgroup/cpu/cpu.cfs_period_us; }' 2>&1 | sed 's/^/    /'
echo "  cpuset.cpus.effective  <-- KALAU INI CUMA SATU CPU, ITU JAWABANNYA:"
docker exec "$C" sh -c 'cat /sys/fs/cgroup/cpuset.cpus.effective 2>/dev/null \
  || cat /sys/fs/cgroup/cpuset/cpuset.cpus 2>/dev/null \
  || echo "(cpuset tidak terlihat)"' 2>&1 | sed 's/^/    /'

echo
echo "[1.6] cpu.stat awal (baseline throttling)"
docker exec "$C" sh -c 'cat /sys/fs/cgroup/cpu.stat 2>/dev/null \
  || cat /sys/fs/cgroup/cpu/cpu.stat 2>/dev/null' 2>&1 | sed 's/^/    /'

echo
echo "[1.7] Affinity proses nyata (dari host)"
PID=$(docker inspect "$C" --format '{{.State.Pid}}' 2>/dev/null)
echo "  pid utama container = $PID"
if [ -n "$PID" ] && [ "$PID" != "0" ]; then
  command -v taskset >/dev/null 2>&1 && taskset -pc "$PID" 2>&1 | sed 's/^/    /'
  [ -r "/proc/$PID/status" ] && grep -E 'Cpus_allowed_list|Mems_allowed_list' "/proc/$PID/status" 2>/dev/null | sed 's/^/    /'
fi

# =========================================================================
# BAGIAN 2-5 + 7 dijalankan DI DALAM container, sebagai satu program Python.
# Dijadikan satu supaya pengukuran cgroup dan beban terjadi di proses yang
# sama - membaca usage_usec dari luar sambil membebani dari dalam akan
# mencampur akuntansi.
# =========================================================================

PYPROG=$(cat <<'PYEOF'
import os, sys, time, math, statistics
import multiprocessing as mp

V2 = os.path.exists("/sys/fs/cgroup/cpu.stat") and not os.path.exists("/sys/fs/cgroup/cpuacct")

def read_cpu_stat():
    """usage_usec kumulatif + penghitung throttling, cgroup v1 maupun v2."""
    d = {}
    try:
        with open("/sys/fs/cgroup/cpu.stat") as f:
            for line in f:
                k, _, v = line.partition(" ")
                d[k.strip()] = int(v.strip())
    except FileNotFoundError:
        pass
    if "usage_usec" not in d:
        for p in ("/sys/fs/cgroup/cpuacct/cpuacct.usage", "/sys/fs/cgroup/cpu/cpuacct.usage"):
            try:
                d["usage_usec"] = int(open(p).read().strip()) // 1000
                break
            except Exception:
                pass
    if "nr_throttled" not in d:
        try:
            for line in open("/sys/fs/cgroup/cpu/cpu.stat"):
                k, _, v = line.partition(" ")
                d[k.strip()] = int(v.strip())
        except Exception:
            pass
    return d

def quota_cores():
    try:
        q, p = open("/sys/fs/cgroup/cpu.max").read().split()
        return float("inf") if q == "max" else int(q) / int(p)
    except Exception:
        pass
    try:
        q = int(open("/sys/fs/cgroup/cpu/cpu.cfs_quota_us").read())
        p = int(open("/sys/fs/cgroup/cpu/cpu.cfs_period_us").read())
        return float("inf") if q <= 0 else q / p
    except Exception:
        return float("nan")

# ---- beban CPU murni: tanpa alokasi, tanpa I/O, tanpa syscall di loop ----
def _burn(seconds, out, idx):
    end = time.monotonic() + seconds
    x, n = 1.0, 0
    while time.monotonic() < end:
        for _ in range(4000):
            x = x * 1.0000001 + 1.0
        n += 4000
    out[idx] = n

def burn_parallel(nproc_, seconds):
    """Jalankan nproc_ proses pembakar CPU. Kembalikan (total_ops, wall, cores_terpakai)."""
    arr = mp.Array("q", nproc_)
    before = read_cpu_stat()
    t0 = time.monotonic()
    ps = [mp.Process(target=_burn, args=(seconds, arr, i)) for i in range(nproc_)]
    for p in ps: p.start()
    for p in ps: p.join()
    wall = time.monotonic() - t0
    after = read_cpu_stat()
    used_us = after.get("usage_usec", 0) - before.get("usage_usec", 0)
    cores = (used_us / 1e6) / wall if wall > 0 else float("nan")
    thr = after.get("nr_throttled", 0) - before.get("nr_throttled", 0)
    thr_us = after.get("throttled_usec", after.get("throttled_time", 0)) - \
             before.get("throttled_usec", before.get("throttled_time", 0))
    per = after.get("nr_periods", 0) - before.get("nr_periods", 0)
    return sum(arr), wall, cores, thr, per, thr_us

# ---- jitter penjadwalan: seberapa telat proses dibangunkan ----
def _jit(seconds, out, idx):
    step, lags = 0.005, []
    target = time.monotonic()
    end = target + seconds
    while time.monotonic() < end:
        target += step
        d = target - time.monotonic()
        if d > 0:
            time.sleep(d)
        lags.append((time.monotonic() - target) * 1000.0)
    lags.sort()
    if not lags:
        return
    q = lambda p: lags[min(len(lags) - 1, int(len(lags) * p))]
    out[idx * 4 + 0] = q(0.50)
    out[idx * 4 + 1] = q(0.95)
    out[idx * 4 + 2] = q(0.99)
    out[idx * 4 + 3] = lags[-1]

def jitter(seconds, load_procs=0):
    res = mp.Array("d", 4)
    burners = []
    if load_procs:
        dummy = mp.Array("q", load_procs)
        burners = [mp.Process(target=_burn, args=(seconds + 1, dummy, i)) for i in range(load_procs)]
        for b in burners: b.start()
    p = mp.Process(target=_jit, args=(seconds, res, 0))
    p.start(); p.join()
    for b in burners: b.join()
    return list(res)

if __name__ == "__main__":
    mp.set_start_method("fork", force=True)
    ncpu = os.cpu_count() or 1
    qc = quota_cores()

    print()
    print("------------------------------------------------------------")
    print("## BAGIAN 2 — KECEPATAN SATU CORE (kemampuan mentah)")
    print("------------------------------------------------------------")
    ops, wall, cores, thr, per, thr_us = burn_parallel(1, 4.0)
    single = ops / wall / 1e6
    print(f"  1 proses  : {single:8.2f} Mops/s   (cgroup mencatat {cores:.2f} core terpakai)")
    print()
    print("  Kalau angka ini jauh lebih kecil dari mesin pembanding, sebagian")
    print("  lambatnya memang dari CPU per-core yang lebih pelan - itu bukan")
    print("  bug, itu hardware.")

    print()
    print("------------------------------------------------------------")
    print("## BAGIAN 3 — SKALA MULTI-CORE  <<< PALING MENENTUKAN")
    print("------------------------------------------------------------")
    print(f"  kuota cgroup menjanjikan : {qc} core")
    print(f"  os.cpu_count()           : {ncpu}")
    print()
    print("  proses   Mops/s total   speedup   core terpakai (cgroup)   throttled")
    base = None
    levels = sorted({1, 2, 4, min(8, max(2, ncpu)), ncpu})
    levels = [n for n in levels if n >= 1][:6]
    for n in levels:
        ops, wall, cores, thr, per, thr_us = burn_parallel(n, 4.0)
        m = ops / wall / 1e6
        if base is None:
            base = m
        sp = m / base if base else float("nan")
        pct = (100.0 * thr / per) if per else 0.0
        print(f"  {n:>5}   {m:>12.2f}   {sp:>6.2f}x   {cores:>20.2f}   "
              f"{thr:>5} / {per:<5} periode ({pct:.1f}%)")
    print()
    print("  CARA BACA:")
    print("   - 'core terpakai' = usage_usec cgroup / wall clock. Ini jumlah core")
    print("     yang BENAR-BENAR didapat container, bukan yang dijanjikan kuota.")
    print("   - Kuota 4 tapi 'core terpakai' mentok di ~1,0  -> container efektif")
    print("     terkunci di satu core. Itu menjelaskan docker stats tidak pernah")
    print("     tembus 100% DAN throughput mentok, sekaligus.")
    print("   - speedup datar setelah 1 proses -> sama, tidak ada paralelisme nyata.")
    print("   - throttled tinggi -> CFS throttling; kuota memang mengikat.")
    print("   - speedup naik sampai ~4 lalu datar -> normal, kuota 4 core bekerja.")

    print()
    print("------------------------------------------------------------")
    print("## BAGIAN 5 — JITTER PENJADWALAN (padanan 'event loop lag', tanpa HTTP)")
    print("------------------------------------------------------------")
    print("  Proses minta bangun tiap 5 ms. Selisihnya = telat dijadwalkan.")
    print("  Tidak ada jaringan, tidak ada aplikasi - murni penjadwalan CPU.")
    print()
    p50, p95, p99, mx = jitter(5.0, load_procs=0)
    print(f"  menganggur            : p50 {p50:7.2f}  p95 {p95:7.2f}  p99 {p99:7.2f}  max {mx:8.2f} ms")
    p50, p95, p99, mx = jitter(5.0, load_procs=max(1, int(qc) if qc == qc and qc != float('inf') else ncpu))
    print(f"  saat CPU dibebani     : p50 {p50:7.2f}  p95 {p95:7.2f}  p99 {p99:7.2f}  max {mx:8.2f} ms")
    print()
    print("  max ratusan ms atau lebih saat dibebani = proses tidak dapat giliran.")
    print("  Itu penyebab yang sama dengan lag_max 8,2 detik di workers.py, dan")
    print("  di sini terbukti tanpa melibatkan kode aplikasi sama sekali.")

    print()
    print("------------------------------------------------------------")
    print("## BAGIAN 7 — BANDWIDTH MEMORI (kerja snapshot itu memory-bound)")
    print("------------------------------------------------------------")
    try:
        import numpy as np
        a = np.arange(64 * 1024 * 1024, dtype="float32")   # 256 MB
        t = time.perf_counter(); s = float(a.sum()); seq = time.perf_counter() - t
        print(f"  baca berurutan 256 MB : {256/seq/1024:6.2f} GB/s")
        idx = np.random.randint(0, a.size, 4_000_000)
        t = time.perf_counter(); b = a[idx]; rnd = time.perf_counter() - t
        print(f"  gather acak 4 juta    : {4e6/rnd/1e6:6.2f} Mgather/s  ({rnd*1e3:.1f} ms)")
        del a, b, idx
    except Exception as e:
        print(f"  (numpy tidak tersedia / gagal: {e})")
    print()
    print("  Gather acak inilah yang dilakukan lookup snapshot. Kalau angka ini")
    print("  jauh lebih kecil di server, L3 cache / kecepatan RAM-nya berbeda.")
PYEOF
)

sec "BAGIAN 2-3-5-7 — DIJALANKAN DI DALAM CONTAINER"
echo "(butuh ~45 detik, membuat bebannya sendiri)"
printf '%s' "$PYPROG" | docker exec -i "$C" python - 2>&1

# =========================================================================
sec "BAGIAN 4 — cpu.stat SESUDAH semua beban (bandingkan dengan 1.6)"
# =========================================================================
docker exec "$C" sh -c 'cat /sys/fs/cgroup/cpu.stat 2>/dev/null \
  || cat /sys/fs/cgroup/cpu/cpu.stat 2>/dev/null' 2>&1 | sed 's/^/    /'
echo
echo "  nr_throttled naik banyak dibanding [1.6] = container ditahan cgroup."
echo "  Catatan: INVESTIGATION.md sec 4 mencoret 'CPU throttling cgroup' hanya"
echo "  dengan menghapus 'cpus:' dari compose. nr_throttled tidak pernah dibaca,"
echo "  jadi hipotesis itu sebenarnya belum diuji langsung."

# =========================================================================
sec "BAGIAN 6 — HOST: STEAL TIME, RUN QUEUE, MEMORI"
# =========================================================================

# Bagian ini HARUS melihat /proc kernel Linux yang sebenarnya. Di Windows,
# /proc yang terlihat shell ini milik Git Bash (palsu, tanpa kolom steal), dan
# di macOS/Windows kernel aslinya ada di dalam VM Docker. Container dengan
# --pid=host melihat /proc kernel yang benar di ketiga kasus, jadi jalur ini
# dipakai seragam - hasilnya bisa dibandingkan apa adanya antar mesin.

HOSTPROBE=$(cat <<'HPEOF'
echo "  CPU terlihat kernel : $(nproc)"
echo "  loadavg             : $(cat /proc/loadavg)"
echo "  (kolom ke-4 loadavg = proses_runnable/total)"
echo
echo "  [6.1] 6 sampel @1 detik — perhatikan STEAL dan runq"
snap() { awk '/^cpu /{print $2+$3, $4, $5, $6, $7+$8, $9}' /proc/stat; }
p=$(snap); n=0
while [ $n -lt 6 ]; do
  sleep 1
  c=$(snap)
  rq=$(awk '{split($4,a,"/"); print a[1]}' /proc/loadavg)
  echo "$p $c $rq" | awk '{
    du=$7-$1; ds=$8-$2; di=$9-$3; dio=$10-$4; dir=$11-$5; dst=$12-$6;
    t=du+ds+di+dio+dir+dst; if(t<=0) t=1;
    printf "    user=%5.1f%%  sys=%5.1f%%  idle=%5.1f%%  iowait=%5.1f%%  irq=%5.1f%%  STEAL=%5.1f%%  runq=%s\n",
           100*du/t, 100*ds/t, 100*di/t, 100*dio/t, 100*dir/t, 100*dst/t, $13
  }'
  p=$c; n=$((n+1))
done
echo
echo "  [6.2] steal kumulatif sejak boot"
awk '/^cpu /{printf "    user=%s nice=%s system=%s idle=%s iowait=%s irq=%s softirq=%s STEAL=%s\n",$2,$3,$4,$5,$6,$7,$8,$9}' /proc/stat
echo
echo "  [6.3] memori & swap"
free -m 2>/dev/null | sed 's/^/    /'
echo
echo "  [6.4] pressure stall information (kernel >= 4.20)"
for f in /proc/pressure/cpu /proc/pressure/memory /proc/pressure/io; do
  if [ -r "$f" ]; then echo "    $f"; sed 's/^/      /' "$f"; fi
done
HPEOF
)

if docker run --rm --pid=host --privileged "$PROBE_IMAGE" sh -c 'exit 0' >/dev/null 2>&1; then
  docker run --rm --pid=host --privileged "$PROBE_IMAGE" sh -c "$HOSTPROBE" 2>&1
else
  echo "  (container --pid=host gagal; jatuh ke /proc lokal, mungkin tidak akurat)"
  sh -c "$HOSTPROBE" 2>&1
fi

echo
echo "  CARA BACA:"
echo "   runq  >> jumlah core -> terlalu banyak proses runnable, antre CPU"
echo "   STEAL >  0           -> mesin ini VM dan hypervisor-nya mendeschedule"
echo "                           seluruh VM. Inilah satu-satunya hal yang bisa"
echo "                           menghentikan 4 worker independen BERSAMAAN"
echo "                           selama 8 detik, seperti lag_max identik di"
echo "                           INVESTIGATION.md sec 2.2."
echo "   swap terpakai        -> macet berdetik-detik dengan CPU terlihat rendah"

# =========================================================================
sec "SELESAI"
# =========================================================================
cat <<'EOF'
Simpan output ini, lalu bandingkan dengan hasil mesin pembanding.
Tiga angka yang paling menentukan:

  1. BAGIAN 3, kolom "core terpakai" saat jumlah proses = kuota
     Kalau mentok di ~1,0 padahal kuotanya 4, sebabnya ketemu:
     container tidak pernah benar-benar mendapat core yang dijanjikan.

  2. BAGIAN 5, "max" saat CPU dibebani
     Kalau ratusan milidetik sampai detik, prosesnya tidak dapat giliran
     dari penjadwal - dan itu terjadi tanpa kode aplikasi terlibat.

  3. BAGIAN 6, kolom STEAL
     Kalau > 0, hypervisor mencuri CPU dari mesin ini.
EOF
