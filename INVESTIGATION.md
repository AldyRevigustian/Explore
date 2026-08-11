# Investigasi performa: konteks lengkap

Dokumen serah-terima. Semua yang sudah diukur, semua yang sudah dicoret, dan
apa yang masih terbuka — supaya sesi berikutnya tidak mengulang jalan buntu
yang sama.

**Status: BELUM SELESAI.** Penyebabnya belum ditemukan.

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

### 5.0a Jalan pintas: `cek_kemampuan_server.sh`

Ketiga hal di bawah (throttling, cpuset, steal) plus kecepatan per-core,
skala multi-core, jitter penjadwalan, dan bandwidth memori diukur sekaligus
oleh satu skrip read-only:

```bash
bash cek_kemampuan_server.sh 2>&1 | tee hasil_server.txt
```

Angka pembanding dari laptop yang sehat ada di **[HASIL_LAPTOP.md](HASIL_LAPTOP.md)**
— sandingkan per bagian. Tiga angka yang paling menentukan:

| | Laptop | Server kantor |
|---|---|---|
| Core terpakai saat 4 proses | **4,00** dari kuota 4 | ? |
| Jitter max saat dibebani | **3,79 ms** | ? |
| STEAL | **0,0%** | ? |

Skripnya membuat bebannya sendiri, jadi tidak perlu k6.

### 5.0 CFS throttling — belum pernah diukur langsung

Menghapus `cpus:` dari compose dilaporkan tidak berpengaruh, tapi itu perlu
`--force-recreate` untuk benar-benar berlaku; container lama tetap membawa
limit-nya. Ukur langsung, jangan disimpulkan:

```bash
docker exec propensity-api cat /sys/fs/cgroup/cpu.stat
```

`nr_throttled` dan `throttled_usec` besar = kernel menghentikan container tiap
periode. Waktu berhenti itu **tidak terhitung sebagai CPU**, jadi utilisasi
terlihat rendah sementara request tertahan — persis pola 21,9%.

### 5.0b cpuset — CPU yang boleh dipakai, bukan kuota

`cpu_quota` di `/status` membaca `cpu.max` saja. Container bisa punya kuota 4
tapi dibatasi cpuset ke satu CPU, dan itu tidak akan terlihat di sana:

```bash
docker exec propensity-api cat /sys/fs/cgroup/cpuset.cpus.effective
docker exec propensity-api cat /sys/fs/cgroup/cpu.max /sys/fs/cgroup/cpu.weight
docker inspect propensity-api --format \
  'quota={{.HostConfig.CpuQuota}} period={{.HostConfig.CpuPeriod}} cpus={{.HostConfig.CpusetCpus}} shares={{.HostConfig.CpuShares}}'
```

### 5.0c Steal time — server kantor VM atau fisik?

```bash
systemd-detect-virt ; lscpu | grep -i hypervisor
vmstat 1 5     # kolom st (steal), r (run queue)
```

`st` bukan nol = hypervisor mengambil CPU dari VM Anda. Tamu melihat 8 core
tapi menerima jauh lebih sedikit, dan steal tidak terhitung sebagai CPU tamu.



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
