# Hasil `cek_kemampuan_server.sh` di laptop — angka pembanding

Ini keluaran [cek_kemampuan_server.sh](cek_kemampuan_server.sh) yang dijalankan
di laptop, dipakai sebagai pembanding untuk hasil yang sama dari server kantor.
Skripnya sendiri sengaja tidak memuat angka-angka ini supaya netral: ia hanya
mengukur, tidak menghakimi.

**Cara pakai:** jalankan skrip yang sama di server kantor, lalu sandingkan
per bagian dengan tabel di bawah.

```bash
bash cek_kemampuan_server.sh 2>&1 | tee hasil_server.txt
```

**Mesin ini:** Intel i9-11900H, 8 physical / 16 logical core, 16 GB RAM host.
Docker Desktop WSL2, VM dapat 16 CPU dan 7,8 GB. Container `cpus: 4`.
Diambil 2026-08-11, container dalam keadaan idle (tanpa k6).

---

## Ringkasan — tiga angka yang paling menentukan

| | Laptop | Server kantor |
|---|---|---|
| **Core terpakai saat 4 proses** (BAGIAN 3) | **4,00** dari kuota 4 | ? |
| **Jitter penjadwalan, max saat dibebani** (BAGIAN 5) | **3,79 ms** | ? |
| **STEAL** (BAGIAN 6) | **0,0%** di semua sampel | ? |

Kalau kolom kanan berbeda jauh, di situlah letak perbedaannya.

Sebagai konteks: `workers.py` di server kantor melaporkan `lag_max` **8.200 ms**
([INVESTIGATION.md](INVESTIGATION.md) §2.2). Laptop ini telat paling parah
**3,79 ms** — selisih lebih dari tiga ordo besaran, dan itu terukur tanpa
melibatkan kode aplikasi sama sekali.

---

## BAGIAN 1 — Identitas & konfigurasi

```
[1.1] CPU host
  nproc = 16
  model name  : 11th Gen Intel(R) Core(TM) i9-11900H @ 2.50GHz

[1.2] VM atau fisik?
  flag 'hypervisor' ADA di /proc/cpuinfo   (WSL2 memang VM ringan)

[1.3] Docker daemon
  NCPU=16  MemTotal=8189571072  OSType=linux
  Kernel=6.6.87.2-microsoft-standard-WSL2  Driver=overlayfs  Runtime=runc
  Server=28.3.2

[1.4] Batas CPU container — konfigurasi Docker
  quota=0 period=0 nanocpus=4000000000 cpuset= shares=0
  memlimit=17179869184 oomkilled=false restarts=0

[1.5] Batas CPU container — dari DALAM cgroup
  nproc di dalam container : 16
  cpu.max                  : 400000 100000      (= 4 core)
  cpuset.cpus.effective    : 0-15               (bebas di 16 CPU)

[1.6] cpu.stat awal
  usage_usec 515146933 / nr_periods 16289 / nr_throttled 7 / throttled_usec 2786279
```

Catatan: `cpuset` kosong di `docker inspect` **dan** `0-15` di cgroup — container
bebas dijadwalkan ke CPU mana pun. Kalau di server nilainya satu CPU saja
(mis. `0`), kuota 4 core tidak ada artinya dan pertanyaan "kenapa `docker stats`
tidak pernah tembus 100%" langsung terjawab.

---

## BAGIAN 2 — Kecepatan satu core

```
1 proses  :  37.88 Mops/s   (cgroup mencatat 1.10 core terpakai)
```

Run kedua memberi 35,77 Mops/s, jadi variasinya ±5%. Anggap **~36 Mops/s**.

---

## BAGIAN 3 — Skala multi-core (paling menentukan)

```
kuota cgroup menjanjikan : 4.0 core
os.cpu_count()           : 16

proses   Mops/s total   speedup   core terpakai (cgroup)   throttled
    1          35.77     1.00x                   1.03       0 / 40    (0.0%)
    2          61.48     1.72x                   2.01       0 / 40    (0.0%)
    4         114.20     3.19x                   4.00      25 / 40   (62.5%)
    8          89.30     2.50x                   4.04      40 / 40  (100.0%)
   16          58.03     1.62x                   3.98      41 / 41  (100.0%)
```

Yang perlu dibaca: kolom **core terpakai** naik bersih 1 → 2 → 4 dan berhenti
tepat di **4,00**, persis kuotanya. Laptop ini benar-benar mendapat 4 core.

Throttling 62–100% di level 4 ke atas itu **normal dan sehat** — artinya kuota
memang mengikat karena beban memintanya. Yang tidak normal adalah throttling
tinggi sementara "core terpakai" jauh di bawah kuota.

Turunnya Mops/s di 8 dan 16 proses adalah biaya context switch antar proses
yang berebut kuota yang sama; "core terpakai" tetap 4, jadi kapasitasnya utuh.

---

## BAGIAN 5 — Jitter penjadwalan

Proses minta bangun tiap 5 ms; selisihnya = telat dijadwalkan. Tanpa HTTP,
tanpa aplikasi — murni penjadwalan CPU.

```
menganggur          : p50 0.09  p95 0.18  p99 0.22  max 1.46 ms
saat CPU dibebani   : p50 0.07  p95 0.15  p99 0.19  max 3.79 ms
```

Ini padanan langsung `lag` di `workers.py`, tapi terisolasi dari kode aplikasi.
Kalau di server angkanya ratusan milidetik sampai detik, maka `lag_max` 8,2 detik
itu bukan ulah aplikasi — prosesnya memang tidak dapat giliran dari penjadwal.

---

## BAGIAN 7 — Bandwidth memori

```
baca berurutan 256 MB :  15.54 GB/s
gather acak 4 juta    :  85.26 Mgather/s  (46.9 ms)
```

Gather acak inilah yang dikerjakan lookup snapshot. Sejalan dengan
`bench_lookup.py` di mesin ini (19,3 µs/request → 51.745 rps satu core).

---

## BAGIAN 4 — cpu.stat sesudah semua beban

```
usage_usec 697795989
nr_periods 18340
nr_throttled 339        (naik dari 7)
throttled_usec 143125357
```

Naik karena BAGIAN 3 memang sengaja membebani sampai kuota. Yang penting
diperhatikan di server: apakah `nr_throttled` sudah tinggi **saat beban HTTP
biasa**, bukan saat tes sintetis ini.

Catatan: [INVESTIGATION.md](INVESTIGATION.md) §4 mencoret "CPU throttling cgroup"
hanya dengan menghapus `cpus:` dari compose. `nr_throttled` tidak pernah dibaca,
jadi hipotesis itu sebenarnya belum benar-benar diuji.

---

## BAGIAN 6 — Host: steal time, run queue, memori

Dibaca lewat container `--pid=host --privileged` agar yang terlihat adalah
`/proc` kernel Linux yang sebenarnya, bukan `/proc` palsu milik Git Bash.

```
CPU terlihat kernel : 16
loadavg             : 1.46 0.52 0.38 2/604

6 sampel @1 detik:
  user= 0.7%  sys= 0.4%  idle=98.8%  iowait=0.1%  irq=0.0%  STEAL=0.0%  runq=2
  user= 0.7%  sys= 0.7%  idle=98.3%  iowait=0.2%  irq=0.2%  STEAL=0.0%  runq=1
  user= 0.0%  sys= 0.1%  idle=99.7%  iowait=0.1%  irq=0.1%  STEAL=0.0%  runq=1
  user= 0.2%  sys= 0.2%  idle=99.6%  iowait=0.0%  irq=0.0%  STEAL=0.0%  runq=4
  user= 0.4%  sys= 0.4%  idle=98.9%  iowait=0.0%  irq=0.2%  STEAL=0.0%  runq=1
  user= 0.1%  sys= 0.4%  idle=99.3%  iowait=0.1%  irq=0.1%  STEAL=0.0%  runq=1

steal kumulatif sejak boot: STEAL=0

memori:
              total   used   free  shared  buff/cache  available
  Mem:         7810   1030   5933       5         847        6589
  Swap:        2048      0   2048

pressure stall information:
  /proc/pressure/cpu     some avg10=2.60 avg60=5.35 avg300=2.24   full avg10=0.00
  /proc/pressure/memory  some avg10=0.00                          full avg10=0.00
  /proc/pressure/io      some avg10=0.00                          full avg10=0.00
```

**STEAL nol, swap nol, PSI memory nol.** Tidak ada yang mencuri CPU dari mesin
ini dan tidak ada tekanan memori.

`runq` maksimal 4 dengan 16 core — jauh dari antre.

---

## Kalau angka server ternyata mirip semua

Berarti kapasitas mentahnya memang setara, dan penyebabnya bukan CPU maupun
penjadwalan — melainkan sesuatu di jalur request yang belum diukur (jaringan
fisik di depan server, proxy, atau load balancer). Dalam kasus itu langkah
berikutnya adalah BAGIAN 5 matriks 2×2 di [INVESTIGATION.md](INVESTIGATION.md) §7
dijalankan langsung di server, bukan lagi tes kapasitas.
