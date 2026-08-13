# Investigasi performa: konteks lengkap

**STATUS: SELESAI. Penyebabnya `access_log: true`.**

Mematikan log per request menaikkan throughput di server kantor dari
**~1.000 rps menjadi ~16.000 rps**. Requirement 2500 user di bawah 100 ms
terpenuhi.

## Kenapa satu baris log memangkas throughput 16x

Bukan biaya per-request, melainkan **kontensi**. Di container, stdout semua
worker masuk ke **satu pipe** menuju log driver Docker. Menulis ke pipe itu
sinkron dan pipe-nya dipakai bersama, jadi setiap worker mengantre di lock
yang sama. Worker tidak melambat sendiri-sendiri — mereka saling menahan.

Itu menjelaskan setiap gejala yang sebelumnya tidak masuk akal:

| Temuan | Penjelasannya |
|---|---|
| CPU worker cuma 22% dari satu core | Terblokir di `write()`, bukan menghitung |
| `lag_max` identik di 4 worker (8209/8209/8250/8193 ms) | Satu pipe, satu lock — bukan mesin yang membeku |
| Sama identiknya di **56** worker (11737–11872 ms) | Semakin banyak worker, semakin sengit rebutan pipe-nya |
| `app_p99` 0,2 ms dan `took_ms` 0,04 ms | Handler-nya memang secepat itu |
| `bench_lookup` 16,3 µs — lebih cepat dari laptop | Tidak menyentuh logging sama sekali |
| Tes kapasitas CPU semuanya sehat | Sama, tidak ada logging |
| Nol 503, nol error, nol paket hilang | Memang tidak ada yang rusak |
| Tujuh commit perubahan kode tidak menggerakkan apa pun | Biayanya tidak pernah ada di jalur yang diubah |
| Laptop cepat dengan kode yang sama | `docker-compose.yml` menyetel `API_ACCESS_LOG=false` untuk service `api` |
| Plafon ~900–1.300 rps | README repo ini sudah menyebut ambang "~1000 rps" sejak awal |

## Kenapa butuh selama ini

Hipotesis ini **diuji di awal dan salah dicoret**. Pengujiannya menyalurkan
log ke `cat > file` di disk lokal yang cepat, dapat penalti cuma 35%, lalu
disimpulkan bukan penyebabnya. Sink-nya yang salah, bukan hipotesisnya —
biaya sebenarnya muncul dari pipe bersama menuju log driver Docker, bukan
dari menulis ke disk.

Pelajaran yang sama seperti di bagian 9: menguji sebuah hipotesis dengan
setup yang tidak menyerupai kondisi yang sakit sama saja dengan tidak
mengujinya.

## Yang sudah diperbaiki

- `configs/api_conf.yaml`: `access_log` sekarang default **`false`**
- `/status` melaporkan `access_log`, jadi terlihat saat mendiagnosis
- Service mencetak peringatan saat startup kalau menyala
- Dokumentasi lama "20–30%" diganti dengan angka terukur 16x

---

Sisa dokumen di bawah adalah riwayat investigasi: semua yang diukur dan semua
yang dicoret. Dipertahankan karena alat dan angkanya tetap berguna, dan
karena catatan jalan buntunya mencegah pengulangan.

---

## 1. Masalahnya dalam satu paragraf

API lookup propensity (FastAPI + uvicorn + snapshot numpy di-mmap). Requirement:
**2500 concurrent user, ramp 100/detik, 120 detik, 10 juta nasabah (30 juta
baris), rata-rata di bawah 100 ms.**

Yang terjadi: throughput mentok di **~1.000–1.250 rps** apa pun yang dicoba,
dengan latency rata-rata **1,2–1,9 detik** dan p95 **7–8 detik**. Tidak ada
error, tidak ada 503, tidak ada paket hilang.

Anehnya, **handler-nya sendiri terukur 0,04–0,2 ms** dan **CPU server cuma
terpakai 22% dari satu core** (dari jatah 4). Server yang menganggur tidak
bisa jenuh — jadi antreannya ada di suatu tempat sebelum request masuk ke
aplikasi, dan tempat itu belum ditemukan.

---

## 2. Angka dari mesin yang sakit (server kantor, 8 core, API cpus 4)

### 2.1 Kerja data — SEHAT

`docker exec -it propensity-api python bench_lookup.py`

```
customers  : 10,000,000      lookup : lut       mapped : 229 MB
row_index    7.0 us
gather       7.6 us
build        1.4 us
TOTAL       16.3 us/request  ->  61,000 rps on one core
```

Lebih cepat daripada mesin pembanding (19,4 µs). **Kerja datanya bukan
penyebabnya.**

### 2.2 Per-worker saat beban — INI YANG PALING PENTING

`docker exec -it propensity-api python workers.py` (saat k6 membebani)

```
     pid     req/s    cpu%  lag_avg   lag_max  app_p99  majflt
      14     264.6     5.5   315.18    8209.7      0.2       0
      15     268.9     5.9   307.03    8209.2      0.2       0
      16     243.9     5.1   320.91    8250.7      0.2       0
      17     266.1     5.5   339.96    8193.4      0.2       0
   total    1043.5    21.9

retrans_segs+0  listen_overflows+0  listen_drops+0
somaxconn=4096  accept_queue=0  cpu_quota=4
```

Yang harus diperhatikan:

- Beban **terbagi rata** antar 4 worker
- CPU total **21,9% dari satu core** — worker 95% menganggur
- `app_p99` **0,2 ms** — aplikasi menjawab instan
- `lag_max` **8,2 detik**, dan **nyaris identik di keempat worker**
  (8209,7 / 8209,2 / 8250,7 / 8193,4)
- `majflt` 0, tidak ada paket hilang

Little's law: 264 rps × 0,2 ms = **0,05 request** berada di dalam aplikasi
pada satu waktu. Aplikasinya benar-benar kosong.

### 2.3 Satu request dari dua sisi

Postman menembak sekali saat k6 membebani:

| | |
|---|---|
| `meta.took_ms` (ukuran server) | **0,04 ms** |
| Jam dinding Postman | **3 detik**, pernah 6–8 detik |

### 2.4 Hasil generator

| Tool | Dijalankan dari | rps | avg | p95 |
|---|---|---|---|---|
| Locust, 8 worker | server | ~907 | 1,27 s | p99 6,9 s |
| k6, cpus 4 | server | 1.217 | 1,26 s | 7,07 s |
| k6, cpus 2 | server | 1.106 | 1,74 s | 8,02 s |
| JMeter, 2500 thread | **laptop** | ~1.050 | 1,61–1,90 s | max 11,07 s |

Distribusinya **bimodal**: median 3,8–5,4 ms, tapi p90 6,7–7,5 detik. Sebagian
besar request cepat; sekitar sepertiga macet berdetik-detik.

`min` k6 = 19 µs, `min` JMeter dari laptop = 12 ms (RTT jaringan). Jadi jalur
cepatnya memang ada dan berfungsi.

### 2.5 Sapuan VU — plafonnya laju, bukan jumlah user

| VU | avg | rps |
|---|---|---|
| 100–500 | **< 100 ms** | ~1.250 |
| 2500 | 1,74 s | ~1.220 |

Menaikkan user 5x memberi **nol** tambahan rps. Semuanya jadi antrean.

---

## 3. Angka dari mesin sehat (pembanding)

4 core Intel Xeon 2,80 GHz, L3 33 MB. API di 3 core, generator di 1 core.
Snapshot sintetis 10 juta nasabah, 3 pygroup.

Beban identik (2500 VU, ramp 100/detik, 120 detik):

| | Hasil |
|---|---|
| avg | **1,4 ms** |
| p95 | 4,9 ms |
| p99 | 18,3 ms |
| throughput | 8.277 rps |
| total request | 993.292, 0 error |

`workers.py` di mesin sehat, beban sama:

```
     pid     req/s    cpu%  lag_win   lag_max  app_p99  majflt
    2212    2008.7    42.7      1.1      25.8      0.2       0
    2213    2134.2    42.7      1.0      39.2      0.2       0
    2214    2077.1    42.7      0.9      43.0      0.2       0
    2215    1883.0    40.6      0.9      26.3      0.2       0
   total    8103.0   168.8
```

`probe.py` di mesin sehat, saat beban 2500 user:

```
keep-alive  client: p50 0.6 ms  p95  1.4  max  11.5   server: p50 0.060 ms
new conn    client: p50 0.9 ms  p95 21.8  max 151.1   server: p50 0.060 ms
```

**Perbandingan kuncinya:** mesin sehat memakai **168% CPU** untuk 8.103 rps.
Mesin yang sakit memakai **21,9% CPU** untuk 1.043 rps. Kedua-duanya sekitar
0,2 ms CPU per request — jadi efisiensinya sama. Yang sakit hanya tidak pernah
kebagian pekerjaan.

---

## 3b. Reproduksi di laptop — SEHAT (spesifikasi setara server kantor)

Windows 11, Docker Desktop WSL2, 16 vCPU untuk VM, ~7,8 GB RAM VM. API
`cpus: 4`, kode identik, snapshot 10 juta nasabah, k6 2500 VU ramp 100/detik
120 detik — profil yang sama persis dengan server kantor.

| Run | p95 | p99 | rps | error |
|---|---|---|---|---|
| 1 | 16,23 ms | 41,13 ms | 7.246 | 0% |
| 2 | 30,45 ms | 80,33 ms | 7.151 | 0% |
| 3 | 14,27 ms | 40,18 ms | 7.316 | 0% |

`docker stats` saat dibebani: min 144,5% / avg **167,2%** / max 214,9%.
Idle setelah tes: 0,5–1,0%.

`workers.py` saat beban penuh:

```
     pid     req/s    cpu%  lag_win   lag_max  app_p99  majflt
      23    1865.7    42.5      0.5       6.1      0.2       0
      24    2102.1    47.0      0.6      13.3      0.2       0
      25    2155.5    47.9      0.5      21.2      0.2       0
      26    1995.9    44.3      0.5      32.9      0.2       0
   total    8119.3   181.7
```

`bench_lookup`: 19,3 µs, 51.745 rps/core. `reload_count` tetap **1** melewati
dua run penuh. Matriks 2×2 saat beban penuh: keempatnya **< 3 ms**. TCP
counter semua 0. `loadavg` 3,66 dari 16 core, swap **0 KB terpakai**.

### Perbandingan yang menentukan

| | Laptop | Server kantor |
|---|---|---|
| Throughput | 8.119 rps | 1.043 rps |
| CPU container | **181,7%** | **21,9%** |
| **CPU per request** | **0,224 ms** | **0,210 ms** |
| `lag_max` | 32,9 ms | 8.209 ms |
| `app_p99` | 0,2 ms | 0,2 ms |
| `bench_lookup` | 19,3 µs | 16,3 µs |

**Efisiensi per request-nya identik** — server kantor bahkan sedikit lebih
irit, dan `bench_lookup` di sana lebih cepat. Kodenya tidak lebih lambat di
sana sedikit pun.

Yang berbeda cuma satu: container di server kantor tidak pernah mendapat lebih
dari **0,22 core** dari jatah 4, sementara laptop memakai 1,8 core. Selisih CPU
8,3x menghasilkan selisih throughput 7,8x. Itu seluruh perbedaannya.

**Pertanyaannya sekarang bukan lagi "kenapa API lambat", melainkan "kenapa
container itu tidak bisa mendapat CPU".** Kode terbukti sehat di tiga mesin
berbeda; jangan diubah lagi.

Catatan: `bench_lookup` — proses tunggal, tanpa jaringan — mendapat **satu core
penuh** di server kantor (61k rps/core). Jadi mesinnya sanggup memberi CPU. Yang
tidak terjadi adalah saat empat worker melayani trafik jaringan.

## 4. Sudah dicoret (jangan diulang)

| Hipotesis | Cara mencoretnya |
|---|---|
| Lookup/binary search lambat | `bench_lookup` di mesin mereka: 16,3 µs |
| Data 10 juta lebih berat dari 1 juta | Terukur; setelah LUT, 10 juta lebih cepat daripada 1 juta dulu |
| Generator (Locust/k6) yang mentok | JMeter dari **mesin fisik lain** memberi plafon sama |
| Rebutan CPU host dengan generator | Sama, JMeter dari laptop |
| Ketimpangan worker (accept race) | SO_REUSEPORT dipasang; pembagian jadi 26/26/25/23% — angka tidak bergerak |
| CPU throttling cgroup | `cpus:` dihapus dari compose — tidak ada bedanya |
| Paket hilang / accept queue penuh | `retrans_segs`, `listen_overflows`, `listen_drops` semuanya +0 |
| `somaxconn` kepotong | Sudah 4096, diverifikasi di dalam container |
| Server ASGI lain lebih cepat | granian 17.921 rps vs uvicorn 31.730 rps — uvicorn menang |
| `cust_no` non-numerik (jalur object) | Cuma 4x lebih lambat, bukan 60x |
| Storage lambat / page fault | `majflt` 0 |

**Enam commit perubahan kode tidak menggerakkan angka mereka sama sekali.**
Itu sendiri bukti kuat bahwa jalur request bukan penyebabnya.

---

## 5. MASIH TERBUKA — mulai dari sini

Pertanyaannya sekarang sempit: **kenapa container di server kantor tidak bisa
mendapat lebih dari 0,22 core, padahal jatahnya 4 dan mesinnya sanggup memberi
satu core penuh ke `bench_lookup`?**

Semua yang di bawah ini dijalankan **di server kantor**, tidak ada gunanya
diulang di mesin sehat.

### 5.0 SUDAH DIJAWAB — kapasitas mesin bukan penyebabnya

`cek_kemampuan_server.sh` sudah dijalankan di kedua mesin. Hasil lengkap:
[HASIL_SERVER.md](HASIL_SERVER.md) dan [HASIL_LAPTOP.md](HASIL_LAPTOP.md).

| | Server | Laptop | |
|---|---|---|---|
| Kecepatan 1 core | **42,50 Mops/s** | 36 Mops/s | server lebih cepat |
| Core terpakai saat 4 proses | **3,99** dari 4 | 4,00 dari 4 | sama |
| `cpuset.cpus.effective` | 0-7 | 0-15 | dua-duanya bebas |
| Jitter max saat dibebani | **4,54 ms** | 3,79 ms | sama |
| STEAL | **0,0%** | 0,0% | sama |
| `nr_throttled` sebelum tes | 5 / 8.068 periode | 7 / 16.289 | sama |

**Ikut tercoret, kali ini dengan pengukuran langsung, bukan inferensi:**
CFS throttling, cpuset, CPU shares, kecepatan per-core, jitter penjadwalan,
steal time hypervisor. Container itu **sanggup** memakai keempat core-nya —
ia hanya tidak pernah sampai ke sana saat melayani HTTP.

### 5.0aa KONTROL — ini yang paling menentukan sekarang

Setiap pengukuran sejauh ini menembak `propensity_api`, jadi angka buruk apa
pun selalu bisa dibantah dengan "mungkin aplikasinya". Kontrolnya tidak pernah
dijalankan: **beban yang sama, ke server yang jelas bukan bottleneck.**

```bash
docker compose --profile baseline up -d nginx-baseline
docker compose --profile baseline run --rm k6-baseline
```

nginx menyajikan halaman statis di jaringan Docker yang sama, profil beban
identik (2500 VU, ramp 100/detik, think 0,1–0,5 detik). Tidak ada Python,
tidak ada snapshot, tidak ada numpy.

**Jangan menunggu angka puluhan ribu.** Dengan 2500 VU dan think time 0,3
detik, beban yang ditawarkan dibatasi aritmetika: `2500 / (0,3 + latency)`
≈ **8.200 rps**, seberapa cepat pun servernya. Yang dicari bukan angka besar,
melainkan apakah nginx **mencapai plafon yang sama** seperti di mesin sehat.

| Hasil | Kesimpulan |
|---|---|
| nginx ~7.000–8.200 rps, API ~1.300 | Jalur jaringan sehat — masalahnya benar-benar di proses API |
| **nginx JUGA mentok ~1.300 rps** | **Aplikasi tidak terlibat sama sekali.** Yang mentok mesin atau jalur jaringannya |

Kemungkinan kedua akan mengeluarkan kode dari daftar tersangka tanpa perlu
tafsiran, dan menjelaskan kenapa tujuh commit tidak menggerakkan apa pun.

Jalankan **di kedua mesin**, karena angka laptop juga belum pernah diambil.
Sebagai patokan: API di laptop mencapai 7.245 rps pada profil ini — sudah
menyentuh plafon — jadi nginx di sana semestinya mendarat di kisaran yang sama.

**Tambahan: ukur kapasitas sebenarnya, bukan plafon beban.** Tanpa think time
dan dengan VU sedikit, angkanya tidak lagi dibatasi aritmetika, dan selisih
antar mesin jadi paling kentara:

```bash
VUS=200 THINK_MIN=0 THINK_MAX=0 DURATION=30s \
  docker compose --profile baseline run --rm k6-baseline
```

Mesin sehat menembus puluhan ribu rps di sini. Kalau server kantor tetap di
kisaran seribuan sementara laptop puluhan ribu, jalur jaringannya terbukti
timpang tanpa melibatkan kode sama sekali.

### 5.0ab Emulasi perangkat VM — belum pernah dicek

`[1.2]` di [HASIL_SERVER.md](HASIL_SERVER.md) melaporkan:

```
product_name = Standard PC (i440FX + PIIX, 1996)
sys_vendor   = QEMU
```

Itu machine type QEMU default yang kuno. Kalau NIC-nya **diemulasi**
(e1000/e1000e/rtl8139) alih-alih **virtio**, tiap paket memicu VM exit yang
mahal: jaringan jadi berkali-kali lipat lebih lambat sementara komputasi murni
tetap kencang — persis pola "cepat di semua tes CPU, lambat begitu bicara
jaringan".

Terukur juga di `vmstat`: **122.000–186.000 interupsi/detik untuk 1.315 rps**,
sekitar **120 interupsi per request**. Trafik sebesar itu semestinya
menghasilkan ribuan, bukan ratusan ribu.

```bash
# driver NIC di host: virtio_net = sehat, e1000/rtl8139 = emulasi
ethtool -i $(ip -o -4 route show to default | awk '{print $5}') | head -3
lspci | grep -i ethernet

# siapa yang menghasilkan interupsi sebanyak itu
cat /proc/interrupts | awk 'NR==1 || $NF ~ /virtio|eth|ens|enp/'
```

### 5.0b Memori — SUDAH DICORET

Diukur saat beban penuh: `majflt` **0** di keempat worker, `si`/`so` di
`vmstat` nol (kolom `swpd` 8 GB itu statis, sisa lama yang tidak aktif),
`wa` **0**, `free` stabil 3,16 GB. Tidak ada halaman yang ditarik dari disk.

Catatan lama tentang tekanan memori di bawah ini dipertahankan sebagai
riwayat, tapi hipotesisnya sudah gugur.

### 5.0b-lama Yang tersisa dari perbandingan itu: MEMORI

| | Server | Laptop |
|---|---|---|
| **Swap terpakai** | **7.841 MB** | **0 MB** |
| RAM free | 3.842 dari 15.683 MB | 5.933 dari 7.810 MB |
| **Jumlah proses** | **3.264** | 604 |
| Memory limit container | **tidak ada** (`memlimit=0`) | 16 GB |

Snapshot 229 MB itu **file-backed mmap** — ia hidup di page cache, bukan di
heap proses. Di mesin yang sudah menekan 7,8 GB ke swap, page cache adalah hal
pertama yang dibuang kernel saat butuh memori. Begitu halaman snapshot
ditendang, setiap lookup jadi baca disk; di VM KVM itu milidetik. Empat worker
berbagi satu antrean I/O akan macet **bersamaan** — bentuk yang sama persis
dengan `lag_max` 8,2 detik yang identik di keempat worker.

**Belum terbukti.** `workers.py` melaporkan `majflt` 0 di satu window yang
pernah diukur; kalau halaman ditarik dari disk, `majflt` harus naik. Perlu
ditangkap saat kejadian:

```bash
# saat k6 membebani — perhatikan kolom majflt
docker exec -it propensity-api python workers.py 15

# memori container: berapa yang sudah tertukar ke swap
docker exec propensity-api sh -c '
  cat /sys/fs/cgroup/memory.current /sys/fs/cgroup/memory.swap.current 2>/dev/null ||
  cat /sys/fs/cgroup/memory/memory.usage_in_bytes /sys/fs/cgroup/memory/memory.memsw.usage_in_bytes'
docker exec propensity-api sh -c '
  grep -E "pgmajfault|pgscan|pgsteal" /sys/fs/cgroup/memory.stat 2>/dev/null ||
  grep -E "pgmajfault|pgpgin" /sys/fs/cgroup/memory/memory.stat'

# di host, saat beban: apakah swap sedang aktif dipakai (si/so bukan nol)
vmstat 1 10
```

| Yang terlihat | Kesimpulan |
|---|---|
| `majflt` naik saat beban | **Ketemu** — halaman snapshot ditarik dari disk |
| `si`/`so` di `vmstat` bukan nol | Sistem sedang swap-in/out saat tes berjalan |
| `pgmajfault` naik di memory.stat | Sama, dari sisi cgroup |
| Semuanya nol | Bukan memori. Lanjut ke 5.4 (jalur jaringan) |

Kalau terbukti, obatnya bukan kode: beri container memory reservation, kurangi
beban lain di VM itu, atau pindahkan `snapshot_dir` ke tmpfs supaya halamannya
tidak bisa direklaim.



### 5.1 Snapshot dimuat ulang saat tes (tersangka kode terkuat)

`refresh_if_changed()` memanggil `Snapshot.warm()`, yang **sinkron** dan
membaca setiap halaman snapshot — **memblokir seluruh event loop**. Ia
dipanggil dari `_poller`, yang berjalan **di setiap worker**. Keempat worker
start bersamaan, jadi poll mereka jatuh tempo bersamaan.

Itu cocok persis dengan `lag_max` 8,2 detik yang **identik di keempat worker**.

**Belum pernah dicek.** `reload_count` di `/status` akan langsung menjawabnya.

### 5.2 `/status` lengkap belum pernah dilihat

Sepanjang investigasi hanya potongan yang dikirim. Belum pernah terlihat:
`admission.peak_inflight`, `admission.shed`, `max_concurrent`, `poll_seconds`,
`last_error`, `refreshing`, `reload_count`, `snapshot.n_pygroup`.

Kalau `n_pygroup` jauh lebih besar dari 3, snapshot mereka jauh lebih besar
daripada yang diuji di sini dan `warm()` jauh lebih lama.

### 5.3 `workers.py` belum pernah dijalankan saat kondisi bersih

Output di bagian 2.2 diambil saat **k6 masih di server**. Waktu JMeter
dijalankan dari laptop (host bersih), sisi server tidak pernah diukur. Angka
`lag` 315 ms itu mungkin ulah k6, mungkin bukan — tidak ada datanya.

### 5.4 Jalur jaringan container belum diisolasi

`probe.py` dari dalam container versus dari luar belum pernah dijalankan
berdampingan. Itu memisahkan "antre di jalur jaringan container" dari "antre
di aplikasi".

### 5.5 Sumber daya host belum dicek saat beban

`vmstat` (kolom `r`, `si`/`so`, `st`), `free -m`, conntrack. Swap adalah
penyebab klasik macet berdetik-detik dengan CPU terlihat rendah.

---

## 6. Alat yang tersedia di repo

| Alat | Fungsi | Cara jalan |
|---|---|---|
| `bench_lookup.py` | Kerja data saja, tanpa HTTP | `docker exec -it propensity-api python bench_lookup.py` |
| `workers.py` | Semua worker sekaligus, per window | `docker exec -it propensity-api python workers.py 10` |
| `probe.py` | Satu request dari dua sisi | `docker exec -it propensity-api python probe.py 200` |
| `serve.py` | Entrypoint, SO_REUSEPORT per worker | CMD image |
| `k6_propensity.js` | Beban, generator termurah | `docker compose --profile k6 run --rm k6` |
| `jmeter_propensity.jmx` | Beban, dari mesin lain | `jmeter -n -t ... -JHOST=...` |
| `/status` | `event_loop`, `net`, `process`, `admission` | `curl localhost:8000/status` |

---

## 7. LANGKAH PENGECEKAN

Dijalankan di laptop, Docker lokal, k6 lokal. Berhenti begitu ada yang
menjawab.

### Peringatan: Docker Desktop (macOS/Windows)

Docker jalan di dalam VM Linux. Trafik **host → published port → VM** lewat
proxy userspace yang lambat dan **bisa sendiri mentok di ~1.000 rps** —
memberi reproduksi palsu.

- Jalankan k6 **sebagai container**, bukan dari host laptop
- Settings → Resources → **minimal 6 CPU**

### Langkah 1 — siapkan

```bash
docker compose build api
ROWS=10000000 docker compose --profile loader run --rm loader
docker compose up -d api
docker compose logs api | head -3
```

Harus muncul `serve: N workers, SO_REUSEPORT on 0.0.0.0:8000`.
Kalau tidak, image belum ter-build ulang.

### Langkah 2 — reproduksi (paling menentukan)

```bash
docker compose --profile k6 run --rm k6
```

| Hasil | Kesimpulan |
|---|---|
| **p95 < 100 ms** | Kode sehat. Penyebabnya lingkungan server kantor. **SELESAI** |
| Mentok ~1.000 rps lagi | Ikut pindah mesin → ada di stack. Lanjut |

### Langkah 3 — lantai kerja data

```bash
docker exec -it propensity-api python bench_lookup.py
```

Harapan: `TOTAL` puluhan µs, `lookup: lut`, `major page faults: 0`.

### Langkah 4 — konfigurasi & reload (celah terbesar saat ini)

```bash
docker exec propensity-api python -c "
import json,urllib.request
d=json.load(urllib.request.urlopen('http://127.0.0.1:8000/status'))
for k in ('reload_count','refreshing','last_error','poll_seconds','cpu_quota'):
    print(k,'=',d.get(k))
print('admission =',d['admission'])
print('snapshot  =',{x:d['snapshot'][x] for x in ('n_cust','n_pygroup','mapped_mb','lookup')})"
```

Ambil **sebelum dan sesudah** tes.

| Yang terlihat | Artinya |
|---|---|
| `reload_count` naik saat tes | `warm()` sinkron memblokir loop → **masalah kode**, lihat 5.1 |
| `last_error` tidak null | Poller gagal berulang |
| `peak_inflight` = `max_concurrent` | Admission control jenuh |
| `n_pygroup` >> 3 | Snapshot jauh lebih besar dari yang diuji di sini |

### Langkah 5 — matriks 2×2 (memisahkan kode dari jaringan)

Jalankan **saat k6 membebani**:

```bash
curl -o /dev/null -s -w 'LUAR  health     : %{time_total}s\n' http://localhost:8000/health/live
curl -o /dev/null -s -w 'LUAR  propensity: %{time_total}s\n' -X POST http://localhost:8000/propensity \
     -H 'content-type: application/json' -d '{"cust_no":["00000000001"],"pygroup_id":1}'

docker exec propensity-api sh -c "curl -o /dev/null -s -w 'DALAM health     : %{time_total}s\n' http://127.0.0.1:8000/health/live"
docker exec propensity-api sh -c "curl -o /dev/null -s -w 'DALAM propensity: %{time_total}s\n' -X POST http://127.0.0.1:8000/propensity -H 'content-type: application/json' -d '{\"cust_no\":[\"00000000001\"],\"pygroup_id\":1}'"
```

`/health/live` melewati admission control dan tidak menyentuh snapshot.

| Pola | Kesimpulan |
|---|---|
| DALAM cepat, LUAR lambat | Jalur jaringan container (veth/bridge/NAT) |
| health cepat, propensity lambat | Jalur request aplikasi |
| Keempatnya lambat | Prosesnya sendiri tidak dijadwalkan |
| Keempatnya cepat | Beban belum jalan; ulangi setelah ramp selesai |

### Langkah 6 — per-worker saat beban

```bash
docker exec -it propensity-api python workers.py 10
```

| Pola | Kesimpulan |
|---|---|
| `lag_win` besar + `cpu%` besar | CPU-bound, tambah core |
| `lag_win` besar + `cpu%` kecil | Tidak dijadwalkan → lihat host (langkah 8) |
| `lag_win` kecil di semua worker | Byte tidak sampai → jaringan |
| Satu pid memegang hampir semua rps | Koneksi tidak terbagi |

### Langkah 7 — TCP

```bash
docker exec propensity-api python -c "
import json,urllib.request
print(json.load(urllib.request.urlopen('http://127.0.0.1:8000/status'))['net'])"
```

Sebelum & sesudah, bandingkan selisihnya. `listen_overflows` atau
`retrans_segs` naik = paket hilang.

### Langkah 8 — sumber daya host saat beban

```bash
vmstat 1 5
free -m
```

Kolom `r` >> jumlah core = rebutan CPU. `si`/`so` bukan nol = **swap**,
penyebab klasik macet berdetik-detik dengan CPU rendah.

---

## 8. Kalau waktunya terbatas

**Langkah 2 dan langkah 5 saja sudah cukup.**

Langkah 2 menjawab pertanyaan terbesar: apakah masalahnya ikut pindah mesin.
Kalau tidak ikut, kodenya memang tidak pernah bermasalah — dan enam commit
yang tidak menggerakkan apa pun konsisten dengan itu.

Langkah 5 memberi empat angka yang memisahkan kode dari jaringan tanpa perlu
tafsiran, cukup dengan `curl`.

---

## 9. Catatan kejujuran untuk sesi berikutnya

Enam hipotesis diajukan dan meleset semua: generator, jalur string, throttling
CPU, ketimpangan worker, kehilangan paket, server ASGI alternatif.

Pola kesalahannya konsisten: **mengusulkan mekanisme, lalu mengujinya di mesin
sehat tempat gejalanya tidak ada.** Membuktikan sesuatu bukan penyebab di mesin
yang sehat tidak memberi informasi apa pun tentang mesin yang sakit.

Yang akhirnya produktif justru pengukuran **di mesin yang sakit**:
`bench_lookup`, `workers.py`, dan `meta.took_ms` versus jam dinding.

Jangan mengubah kode sebelum ada angka baru dari mesin yang bermasalah.
