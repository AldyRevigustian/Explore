# Hasil `cek_kemampuan_server.sh` di server kantor

Keluaran [cek_kemampuan_server.sh](cek_kemampuan_server.sh) dari mesin yang
bermasalah, disandingkan dengan [HASIL_LAPTOP.md](HASIL_LAPTOP.md).

**Mesin:** Intel Xeon Platinum 8462Y+ @ 2,8 GHz, 8 vCPU (4 socket × 2 core),
L3 16 MB, 15,7 GB RAM. **KVM/QEMU — ini VM, bukan bare metal.**
Kernel 4.18 (RHEL 8), Docker 29.6.0. Container `cpus: 4`, tanpa memory limit.

---

## Ringkasan — mesinnya SEHAT, dan lebih cepat dari laptop

| | Server | Laptop | |
|---|---|---|---|
| Kecepatan 1 core | **42,50 Mops/s** | 36 Mops/s | server **lebih cepat** |
| Core terpakai saat 4 proses | **3,99** dari 4 | 4,00 dari 4 | sama |
| `cpuset.cpus.effective` | 0-7 | 0-15 | dua-duanya bebas |
| Jitter max saat dibebani | **4,54 ms** | 3,79 ms | sama |
| STEAL | **0,0%** | 0,0% | sama |
| `nr_throttled` sebelum tes | 5 / 8.068 periode | 7 / 16.289 | sama |
| Gather acak | 50,5 Mgather/s | 85,3 Mgather/s | server 1,7x lebih lambat |

**Semua hipotesis CPU mati.** Container bisa mendapat 4 core penuh, CPU-nya
lebih kencang per-core, penjadwalnya responsif, tidak ada steal, tidak ada
throttling saat beban HTTP biasa.

## Yang berbeda: memori dan kesibukan mesin

| | Server | Laptop |
|---|---|---|
| **Swap terpakai** | **7.841 MB** | **0 MB** |
| RAM free | 3.842 MB dari 15.683 | 5.933 MB dari 7.810 |
| **Jumlah proses** | **3.264** | 604 |
| Memory limit container | **tidak ada** (`memlimit=0`) | 16 GB |

Server sudah mendorong 7,8 GB ke swap dan menjalankan 5x lebih banyak proses.
Itu mesin bersama yang sesak, bukan mesin yang menganggur.

---

## Output lengkap

### BAGIAN 1 — Identitas & konfigurasi

```
[1.1] CPU host
  nproc = 8
  CPU(s):              8      Thread(s) per core: 1
  Core(s) per socket:  2      Socket(s):          4
  Model name:          Intel(R) Xeon(R) Platinum 8462Y+
  CPU MHz:             2800.000
  Hypervisor vendor:   KVM    Virtualization type: full
  L3 cache:            16384K

[1.2] VM atau fisik?
  systemd-detect-virt = kvm
  product_name = Standard PC (i440FX + PIIX, 1996)
  sys_vendor   = QEMU
  kernel = 4.18.0-553.81.1.el8_10.x86_64

[1.3] Docker daemon
  NCPU=8  MemTotal=16445235200  OSType=linux  Driver=overlay2  Server=29.6.0

[1.4] Batas CPU container
  quota=0 period=0 nanocpus=4000000000 cpuset= shares=0
  memlimit=0 memswap=0 oomkilled=false restarts=0

[1.5] Dari DALAM cgroup
  nproc di dalam container : 8
  cpu.max                  : quota=400000 period=100000   (= 4 core)
  cpuset.cpus.effective    : 0-7                          (bebas di 8 CPU)

[1.6] cpu.stat awal
  nr_periods 8068 / nr_throttled 5 / throttled_time 862174422

[1.7] Affinity proses nyata
  pid utama container = 11793
  Cpus_allowed_list: 0-7
```

`cpuset` bebas, kuota 4 core utuh, affinity penuh. **Tidak ada pengekangan CPU
di level konfigurasi.**

### BAGIAN 2 — Kecepatan satu core

```
1 proses  :  42.50 Mops/s   (cgroup mencatat 1.00 core terpakai)
```

Lebih cepat dari laptop (~36 Mops/s). Xeon 8462Y+ generasi Sapphire Rapids.

### BAGIAN 3 — Skala multi-core

```
kuota cgroup menjanjikan : 4.0 core
os.cpu_count()           : 8

proses   Mops/s total   speedup   core terpakai (cgroup)   throttled
    1          42.48     1.00x                   1.01       0 / 40    (0.0%)
    2          84.12     1.98x                   2.00       0 / 40    (0.0%)
    4         167.98     3.95x                   3.99       9 / 40   (22.5%)
    8         159.08     3.75x                   4.01      41 / 41  (100.0%)
```

**Kolom "core terpakai" mencapai 3,99 dari kuota 4.** Skalanya hampir sempurna
(3,95x di 4 proses). Container ini sanggup memakai keempat core-nya.

Ini mematikan hipotesis terkuat sebelumnya: bahwa container terkunci di ~1 core.
Ia tidak terkunci — ia hanya tidak pernah sampai ke sana **saat melayani HTTP**.

### BAGIAN 5 — Jitter penjadwalan

```
menganggur          : p50 0.07  p95 0.10  p99 0.12  max 1.25 ms
saat CPU dibebani   : p50 0.07  p95 0.11  p99 0.41  max 4.54 ms
```

Setara laptop (3,79 ms). **Penjadwal CPU-nya sehat.** `lag_max` 8,2 detik di
`workers.py` tidak bisa dijelaskan oleh penjadwalan CPU.

### BAGIAN 7 — Bandwidth memori

```
baca berurutan 256 MB :   6.60 GB/s      (laptop 15.54)
gather acak 4 juta    :  50.53 Mgather/s (laptop 85.26)
```

Server 1,7x lebih lambat di gather acak — L3 16 MB dan overhead VM. Tapi
`bench_lookup` di sana tetap 16,3 µs (lebih cepat dari laptop 19,3 µs), jadi
ini bukan penyebabnya.

### BAGIAN 4 — cpu.stat sesudah beban sintetis

```
nr_periods 8387  (naik 319)
nr_throttled 71  (naik 66)
throttled_time 16613373330  (naik 15,75 detik)
```

Naik karena BAGIAN 3 sengaja menjenuhkan kuota — itu wajar.

**Yang penting: sebelum skrip ini jalan, `nr_throttled` cuma 5 dari 8.068
periode.** Container ini melewati semua tes k6/Locust/JMeter tanpa throttling
berarti. Hipotesis "CFS throttling" resmi mati, kali ini dengan pengukuran
langsung.

### BAGIAN 6 — Host

```
CPU terlihat kernel : 8
loadavg             : 1.01 0.49 0.41 22/3264

6 sampel @1 detik:
  user=13.9% sys=3.0% idle=82.1% iowait=0.2% irq=0.7% STEAL=0.0% runq=7
  user=12.0% sys=4.9% idle=82.4% iowait=0.0% irq=0.8% STEAL=0.0% runq=2
  user= 7.0% sys=9.1% idle=83.0% iowait=0.1% irq=0.8% STEAL=0.0% runq=2
  user= 7.1% sys=8.6% idle=83.3% iowait=0.0% irq=1.0% STEAL=0.0% runq=2
  user= 2.5% sys=4.1% idle=92.1% iowait=0.6% irq=0.6% STEAL=0.0% runq=3
  user= 2.0% sys=2.6% idle=94.9% iowait=0.0% irq=0.5% STEAL=0.0% runq=1

steal kumulatif sejak boot: STEAL=4032804 dari total ~8,72e9 tick = 0,046%

              total   used   free  shared  buff/cache  available
Mem:          15683   8205   3842       8        3635        7141
Swap:         32767   7841  24926

pressure stall information: (kosong - kernel 4.18 RHEL tidak mengaktifkan PSI)
```

STEAL efektif nol. `runq` wajar. **Tapi swap 7,8 GB terpakai dan cuma 3,8 GB
RAM bebas dari 15,7 GB, dengan 3.264 proses berjalan.**

---

## Kesimpulan

Kapasitas mentah server **bukan** masalahnya, dan sekarang itu terukur, bukan
diduga. CPU lebih cepat, kuota utuh, penjadwal responsif, tanpa steal, tanpa
throttling.

Yang tersisa sebagai perbedaan nyata dengan laptop:

1. **Swap 7,8 GB terpakai** (laptop: nol)
2. **3.264 proses** (laptop: 604) — mesin bersama yang sibuk
3. **Container tanpa memory limit** — bersaing bebas dengan semua itu
4. Ini **VM KVM**, laptop juga VM tapi hanya untuk Docker

Snapshot 229 MB itu file-backed mmap — ia hidup di page cache. Di mesin yang
sudah menekan 7,8 GB ke swap, page cache adalah hal pertama yang dibuang
kernel. Begitu halaman snapshot ditendang, setiap lookup jadi baca disk, dan
di VM itu milidetik. Empat worker berbagi satu antrean I/O akan macet
bersamaan — bentuk yang sama dengan `lag_max` 8,2 detik yang identik.

**Tapi ini belum terbukti**: `workers.py` melaporkan `majflt` 0 pada satu
window yang pernah diukur. Kalau halaman benar-benar ditarik dari disk,
`majflt` harus naik. Langkah berikutnya adalah menangkapnya saat kejadian —
lihat [INVESTIGATION.md](INVESTIGATION.md) §5.
