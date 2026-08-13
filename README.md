# Propensity Store

Pipeline skor propensity: dari DataFrame hasil model ke PostgreSQL dengan
ping-pong slot, lalu dilayani lewat REST API.

```
model (DataFrame wide)
        │
        ▼
pingpong_loader.py ──► PostgreSQL ──► propensity_api.py ──► tim bisnis
                       2 slot + view    snapshot in-memory
```

| Berkas | Isi |
|---|---|
| `config.py` | Pembaca tiga file YAML di bawah |
| `configs/pg_db_conf.yaml` | Koneksi database |
| `configs/api_conf.yaml` | Setelan API |
| `configs/loader_conf.yaml` | Setelan loader |
| `pingpong_loader.py` | Muat batch ke slot inaktif, aktifkan lewat view swap, rollback |
| `propensity_api.py` | FastAPI + asyncpg, snapshot shared-memory |
| `locustfile.py` | Stress test |
| `requirements.txt` | Dependensi Python |
| `Dockerfile.api` | Image API |
| `Dockerfile.locust` | Image generator beban |
| `docker-compose.yml` | API dan Locust di container terpisah |
| `.env.example` | Contoh variabel lingkungan |
| `skema_tabel.html` | Diagram semua tabel |
| `pingpong_diagram.html` | Diagram mekanisme ping-pong |

Kebutuhan: `asyncpg`, `pandas`, `numpy`, `pyarrow`, `pyyaml`, `fastapi`,
`uvicorn`, `orjson`, `locust`.

---

# BAGIAN 0 — Konfigurasi

Tiga file YAML terpisah, masing-masing dibaca sendiri:

| File | Dibaca oleh | Env override |
|---|---|---|
| `configs/pg_db_conf.yaml` | loader + API | `PG_<KEY>` |
| `configs/api_conf.yaml` | API | `API_<KEY>` |
| `configs/loader_conf.yaml` | loader | `LOADER_<KEY>` |

Pencariannya: argumen eksplisit → env `PG_CONFIG_PATH` / `API_CONFIG_PATH` /
`LOADER_CONFIG_PATH` → `./configs/` → `/home/cdsw/configs/`.

**Environment menang atas file.** Ini yang dipakai untuk kredensial supaya
password tidak ikut masuk repo:

```bash
export PG_PASSWORD="$(cat /run/secrets/pg_password)"
```

Nilai di-cast mengikuti tipe di YAML — `API_MAX_ITEMS=99` jadi int,
`LOADER_UNLOGGED_SLOTS=true` jadi bool, `LOADER_INDEX_COLS=cust_no,pygroup_id`
jadi list.

Kalau file hilang atau ada key yang kurang, fungsinya gagal saat start dengan
pesan yang menyebut file dan key mana — bukan diam-diam pakai default.

## `configs/pg_db_conf.yaml`

Dibaca loader dan API. Isinya kredensial, jadi di produksi biarkan `password`
kosong di file dan kirim lewat `PG_PASSWORD`.

| Key | Contoh | Keterangan |
|---|---|---|
| `host` | `10.20.30.40` | Host PostgreSQL |
| `port` | `5432` | |
| `user` | `svc_daropis` | |
| `password` | `""` | Kosongkan di repo; pakai `PG_PASSWORD` |
| `database` | `daropis` | |
| `schema` | `daropis_schema` | Semua tabel dibuat di sini |

---

## `configs/api_conf.yaml`

### `pyissue` — default `nurture`

Menentukan pyissue mana yang dilayani proses ini. **Satu proses hanya melayani
satu pyissue.** Untuk retention, jalankan container terpisah dengan
`API_PYISSUE=retention`.

Nilainya juga menentukan view yang dibaca dan baris mana di
`pyissue_slot_control_arg` yang di-poll.

### `view_pattern` — default `pyissue_{pyissue}_arg`

Pola nama view. `{pyissue}` diganti nilai di atas. Ubah hanya kalau konvensi
penamaan tabel berubah, dan **harus sama persis** dengan `view_pattern` di
`configs/loader_conf.yaml` — kalau beda, API akan mencari view yang tidak
pernah dibuat loader.

### `poll_seconds` — default `300`, minimal `10`

Selang pengecekan `pyissue_slot_control_arg` untuk batch baru. Biaya tiap poll
cuma satu query ringan ke satu baris.

Turunkan ke `60` kalau kamu ingin rollback cepat terlihat di API. Naikkan ke
`900` kalau batch memang cuma sekali sehari dan koneksi database mahal.

Ini **bukan TTL cache** — snapshot tidak kedaluwarsa. Yang dicek cuma "apakah
`batch_id` berubah". Kalau batch gagal berhari-hari, API tetap menyajikan data
lama tanpa membangun ulang apa pun.

### `max_items` — default `10000`

Batas `cust_no` per request. Lebih dari itu dibalas `413 TOO_MANY_ITEMS`.

Ini yang paling berpengaruh ke stabilitas saat beban tinggi. Satu request
memblokir satu worker selama pemrosesannya.

Kurva berikut diukur pada snapshot 10 juta nasabah, `took_ms` sisi server
(bukan round-trip klien), `cust_no` acak seragam:

| Payload | `took_ms` p50 | Biaya per nasabah | Ukuran respons |
|---|---|---|---|
| 10 | ~0,3 ms | 29 µs | 0,6 KB |
| 100 | ~0,5 ms | 4,5 µs | 4,9 KB |
| 1.000 | ~1,3 ms | 1,33 µs | 46,9 KB |
| 5.000 | ~4,3 ms | 0,86 µs | 234 KB |
| 10.000 | ~6,7 ms | 0,67 µs | 468 KB |

Kurvanya **sublinier** — biaya per nasabah justru turun saat batch membesar,
karena overhead tetap per-request terbagi ke lebih banyak nasabah dan akses
memorinya jadi lebih padat. Jadi memecah 10.000 nasabah menjadi 10 request
berisi 1.000 lebih mahal daripada satu request 10.000.

Yang membatasi di payload besar bukan CPU melainkan **ukuran respons**: 468 KB
per request. Di 100 rps itu sudah 47 MB/s. Ukur bandwidth sebelum menaikkan
`max_items` lebih jauh.

Angka di atas berlaku setelah optimasi pengurutan key (lihat `_SORT_MIN` di
`propensity_api.py`). Tanpa itu, payload 10.000 memakan 17,3 ms — biaya per
nasabahnya justru memburuk di batch besar karena binary search mulai
menghantam cache. Dengan pengurutan, 6,7 ms.

### `max_concurrent` — default `32`

Jumlah request yang diproses bersamaan per worker. Lebihnya mengantre; yang
menunggu lebih lama dari `queue_timeout_ms` ditolak dengan `503 SERVER_BUSY`.

**Ini tidak menambah kapasitas.** Kerja handler-nya CPU-bound, jadi angka jauh
di atas jumlah core cuma memperpanjang antrean. Yang didapat adalah antrean
yang terbatas: saat beban melewati kemampuan, klien dapat 503 dalam milidetik
plus header `Retry-After` — bukan menggantung sampai timeout.

Naikkan kalau p95 masih rendah tapi ada 503 (antreannya terlalu pendek).
Turunkan kalau p95 melar padahal 503 nol (antreannya terlalu panjang).

### `queue_timeout_ms` — default `1500`

Batas tunggu sebuah request untuk mendapat slot. Setel di bawah timeout klien —
kalau klien menyerah di 2 detik, `1500` memberi ruang agar 503 sempat sampai.

### `fetch_chunk` — default `1000000`

Baris yang diambil per round-trip saat membangun snapshot. Hanya berpengaruh
saat startup dan refresh, tidak menyentuh jalur request.

Turunkan ke `250000` kalau memori saat build terasa sesak; naikkan kalau
jaringan ke database lambat dan kamu ingin round-trip lebih sedikit.

### `snapshot_dir` — default `/tmp`

Lokasi file snapshot. Setiap worker uvicorn mmap file yang sama, jadi kernel
menyimpan satu set halaman di page cache dan membagikannya ke semua worker —
ini berlaku di filesystem biasa, bukan hanya tmpfs. Syaratnya cuma bisa
ditulis dan cukup besar untuk menampung snapshot.

Akses pertama membaca dari disk; setelah itu melayani dari page cache.
`warm_snapshot` menyentuh semua halaman saat startup supaya request pertama
tidak menanggung biaya itu.

### `access_log` — default `false`

Satu baris log per request berisi `request_id`, status, dan durasi.

**Defaultnya mati, dan ini bukan sekadar penghematan kecil.** Angka lama di
dokumen ini — "20–30%, 332 µs versus 254 µs" — diukur dengan log disalurkan
ke file lokal yang cepat. Di container angkanya sama sekali berbeda:

| | Throughput | p95 |
|---|---|---|
| `access_log: true` | **~1.000 rps** | hitungan **detik** |
| `access_log: false` | **~16.000 rps** | hitungan milidetik |

Diukur di produksi, 10 juta nasabah, 2500 concurrent user. **16x.**

Sebabnya bukan biaya per-request, melainkan **kontensi**. Di container,
stdout semua worker masuk ke satu pipe menuju log driver Docker. Menulis ke
pipe itu sinkron dan pipe-nya dipakai bersama, jadi setiap worker mengantre
di lock yang sama. Worker tidak melambat sendiri-sendiri — mereka saling
menahan.

Gejalanya menyesatkan dan mahal untuk didiagnosis:

| Yang terlihat | Kenapa menipu |
|---|---|
| CPU worker cuma ~20% | Mereka terblokir di `write()`, bukan menghitung — jadi terlihat menganggur |
| `lag_max` event loop identik di **semua** worker | Satu pipe, satu lock. Kelihatan seperti mesinnya yang membeku |
| `latency` dan `took_ms` tetap 0,2 ms | Handler-nya memang benar-benar cepat |
| Tidak ada 503, error, paket hilang | Memang tidak ada yang rusak |

Semua metrik in-process terlihat sehat sementara klien menunggu detik.
Karena itu `/status` sekarang melaporkan `access_log`, dan service mencetak
peringatan saat startup kalau menyala.

Nyalakan sebentar untuk menelusuri keluhan tertentu, lalu matikan lagi.
Error tetap dicatat apa pun nilainya, dan setiap response tetap membawa
`X-Request-Id` untuk korelasi.

```bash
curl -s localhost:8000/status | grep access_log
```

### `warm_snapshot` — default `true`

Menyentuh seluruh halaman snapshot setelah dimuat, supaya request pertama
tidak membayar page fault. Memakan beberapa detik saat startup pada snapshot
besar, dan mencegah lonjakan latency tepat setelah batch berganti.

### `lut_max_mb` — default `512`

Batas memori untuk tabel indeks langsung `cust_no → baris`. Tabel ini
menggantikan binary search dengan **satu** akses memori.

Biayanya 4 byte per angka di rentang antara `cust_no` terkecil dan terbesar —
bukan per nasabah. Jadi nasabah bernomor 1..10.000.000 butuh 40 MB, sedangkan
10 juta nasabah yang tersebar di nomor rekening 11 digit butuh 400 GB dan
otomatis tidak dibuat.

Kalau tabel melebihi batas ini, snapshot tetap memakai binary search — hasilnya
sama persis, hanya lebih lambat. Setel `0` untuk mematikan sepenuhnya.

Tabel disimpan di direktori snapshot sebagai `cust_lut.npy` dan di-mmap, jadi
semua worker berbagi satu salinan. Cek jalur mana yang aktif:

```bash
curl -s localhost:8000/status | grep -E '"lookup"|"lut_mb"'
```

`"lookup": "lut"` berarti satu akses memori per nasabah; `"binary_search"`
berarti `log2(n_cust)` akses — 23 pada 10 juta nasabah.

### `log_level` — default `INFO`

`INFO` mencatat tiap request satu baris beserta `request_id` dan durasi.
Naikkan ke `WARNING` kalau volume log jadi masalah — tapi kamu kehilangan jejak
untuk korelasi saat ada keluhan.

---

## `configs/loader_conf.yaml`

### `view_pattern` — default `pyissue_{pyissue}_arg`

Menentukan nama view **dan** tabel fisik: `<view>_primary` dan
`<view>_secondary`. Harus sama dengan nilai di `configs/api_conf.yaml`.

### `n_processes` — default `4`

Jumlah proses OS yang menjalankan COPY bersamaan. **Samakan dengan jatah vCPU
container, bukan jumlah core host.** Cek lewat `GET /status` field `cpu_quota`,
atau baca `/sys/fs/cgroup/cpu.max`.

Melebihi jatah cuma bikin proses rebutan CPU plus menambah koneksi Postgres
yang bersaing. Kalau menaikkan angka ini tidak mengubah waktu sama sekali,
bottleneck-nya ada di sisi database — lihat Bagian 5.

### `chunks_per_process` — default `4`

DataFrame dipecah jadi `n_processes × chunks_per_process` potongan yang
diantre ke proses-proses tadi.

Kalau cuma dipecah sebanyak jumlah proses dan satu proses kebetulan lebih
lambat, sisanya menganggur menunggu. Dengan potongan lebih banyak, yang selesai
duluan langsung mengambil pekerjaan berikutnya.

### `batch_size` — default `250000`

Baris **wide** yang dikirim dalam satu perintah COPY. Baris long yang ditulis =
`batch_size × jumlah pygroup`.

Terlalu kecil, overhead round-trip jadi dominan. Terlalu besar, buffer per
worker membengkak tanpa tambahan kecepatan berarti. Rentang 100rb–500rb
biasanya sweet spot; pada 250rb buffer per worker sekitar 25 MB.

### `unlogged_slots` — default `false`

Slot `UNLOGGED` diisi lebih cepat karena melewati WAL, tapi **hilang saat
server crash dan tidak ikut replikasi**. Untuk data yang bisa dibangun ulang
dari batch harian, ini bisa diterima — tapi konfirmasi ke DBA dulu.

Di skala besar, untungnya bisa habis: sebelum swap, tabel harus di-`SET LOGGED`
dan itu menulis ulang seluruh isinya ke WAL. Benchmark `true` dan `false` di
server kamu sendiri.

### `index_cols` — default `[cust_no, pygroup_id]`

Index composite pengganti primary key. Melayani pencarian per nasabah maupun
nasabah+pygroup.

Index ini dipakai dua pihak. Yang jelas: siapa pun yang query langsung ke
view. Yang kurang kentara: **API sendiri saat membangun snapshot**, lewat
`SELECT DISTINCT cust_no ... ORDER BY cust_no`. Dengan index composite, query
itu bisa dilayani index-only scan yang hasilnya sudah terurut; tanpa index,
Postgres harus meng-hash lalu mengurutkan ratusan juta baris.

Mengosongkannya (`[]`) memang mempercepat finalisasi loader — build index
bagian termahal di situ — tapi memindahkan biayanya ke startup API. Verifikasi
dengan `EXPLAIN` pada data asli sebelum memutuskan; di data kecil planner
mengabaikan index sehingga hasilnya menyesatkan.

Jangan menambahkan `pygroup_id` sendirian sebagai index terpisah: cardinality-
nya 5–20 dari ratusan juta baris, jadi planner akan memilih seq scan dan
index-nya tidak pernah terpakai.

### `maintenance_work_mem` — default `4GB`

Memori untuk membangun index. Ratusan juta baris butuh sort eksternal puluhan
GB; nilai yang terlalu kecil membuat tahap ini sangat lambat.

Hati-hati: nilai ini dikali `max_parallel_maintenance_workers` (di-set 4 oleh
loader). `8GB × 4` bisa jadi 32 GB dan memicu OOM di server database. Kalau
koneksi putus saat build index, ini tersangka pertama.

### `lock_timeout` — default `10s`

`CREATE OR REPLACE VIEW` mengambil lock ACCESS EXCLUSIVE. Kalau ada query
panjang yang sedang membaca view, swap-nya menunggu. `lock_timeout` mencegah
menggantung selamanya.

### `swap_retries` — default `6`

Berapa kali swap dicoba ulang bila kena lock, dengan jeda 5 detik. Default
memberi toleransi sekitar satu menit. Naikkan kalau ada laporan yang rutin
membaca view selama beberapa menit.

### `verbose` — default `true`

Mencatat progres per potongan COPY beserta `rows/s`. Angka itu yang kamu pakai
untuk menilai apakah masih ada ruang optimasi. Matikan kalau log jadi terlalu
ramai.

---

# BAGIAN 1 — Ping-pong slot

## Cara kerjanya

Tiap pyissue punya **dua tabel fisik** dan **satu view**. Konsumen hanya
membaca view, jadi query mereka tidak pernah berubah meski tabel di
belakangnya bergantian tiap hari.

```
pyissue_nurture_arg_primary     tabel fisik
pyissue_nurture_arg_secondary   tabel fisik
pyissue_nurture_arg             VIEW  ← dibaca konsumen
```

## Aturan inti

Batch selalu ditulis ke slot yang **sedang tidak aktif** — bukan bergantian
buta. Bedanya baru terasa setelah kegagalan:

```
H1 -> primary,   sukses -> aktif = primary
H2 -> secondary, sukses -> aktif = secondary
H3 -> primary,   GAGAL  -> aktif tetap secondary (data H2 utuh)
H4 -> primary lagi      <- secondary masih aktif, tak boleh ditimpa
```

Kalau H4 dipaksa ke secondary (alternasi ketat), data bagus terakhir hilang.
Sudah diuji: tiga kegagalan beruntun sekalipun, view tetap menyajikan H2.

## Sifat aman

- Load menulis ke slot inaktif, jadi slot aktif tidak pernah tersentuh
- View baru dipindahkan setelah load **dan** index selesai
- Job mati di tengah → view tidak pindah → konsumen tetap baca data lama
- Rollback = pindahkan view ke slot satunya, instan, tanpa pindah data

Mode upsert tidak didukung. Ping-pong secara desain adalah full refresh;
untuk upsert isi slot aktif harus disalin dulu ke inaktif.

## Pemakaian

```python
from datetime import datetime
from pingpong_loader import load_pyissue_pingpong, rollback_pyissue, slot_status

hasil = load_pyissue_pingpong(
    df_wide,
    pyissue_name     = "nurture",
    posting_date_key = 2461245,
    last_update_dt   = datetime.now(),
)
print(hasil["active_slot"])     # "primary" atau "secondary"
```

Koneksi dan tuning diambil dari YAML. Argumen eksplisit tetap menang, jadi
satu job bisa menimpa satu setelan tanpa menyalin seluruh config:

```python
load_pyissue_pingpong(df_wide, pyissue_name="nurture",
                      posting_date_key=..., last_update_dt=...,
                      n_processes=8)       # menimpa configs/loader_conf.yaml
```

Fungsinya **sinkron** — aman dipanggil dari CDSW/Jupyter yang event loop-nya
sudah berjalan. Ada juga `load_pyissue_pingpong_async()` bila dipanggil dari
dalam fungsi async.

### Parameter

Setelan tuning ada di `configs/loader_conf.yaml` (tabel di Bagian 0). Yang
diberikan per pemanggilan:

| Parameter | Keterangan |
|---|---|
| `df_wide` | DataFrame wide dari model |
| `pyissue_name` | Menentukan nama tabel dan isi `pygroup_ref_arg` |
| `posting_date_key`, `last_update_dt` | Isi satu baris batch metadata |
| `propensity_cols` | `{nama_kolom_df: nama_pygroup}`. Bila `None`, kolom float dideteksi otomatis |
| `exclude_cols` | Kolom yang dikecualikan saat deteksi otomatis |
| `cust_col` | Nama kolom identitas, default `cust_no` |
| `force_slot` | Paksa `primary`/`secondary`; untuk uji coba saja |

### Deteksi kolom otomatis

Kolom bertipe float dianggap pygroup. Yang dilewati: `cust_col` plus kolom
sistem (`last_update_dt`, `posting_date_key`, `metadata_id`, `pyissue`,
`pygroup_id`, `pygroup_name`).

Untuk job produksi, **isi `propensity_cols` manual**. Deteksi otomatis enak
untuk eksplorasi, tapi di produksi kamu justru ingin gagal keras ketika model
mengubah nama kolom — bukan diam-diam mendaftarkan pygroup baru.

### Sebelum memuat data besar

```python
df_wide["cust_no"] = df_wide["cust_no"].astype("string[pyarrow]")
```

Kolom bertipe `object` berisi jutaan PyObject yang refcount-nya tersentuh saat
child membaca, sehingga copy-on-write pecah dan memori berlipat per proses.
Loader mencetak `[WARN]` bila mendeteksi ini.

### Rollback

```python
rollback_pyissue(pyissue_name="nurture")
```

Hanya bisa mundur satu langkah — slot cadangan cuma satu. Yang tersimpan
selalu persis dua versi: yang aktif dan satu sebelumnya. Memanggil rollback
dua kali berturut-turut mengembalikanmu ke posisi semula.

Kalau butuh riwayat lebih panjang, itu perlu tabel arsip terpisah, bukan slot
ketiga.

### Status

```python
slot_status(pyissue_name="nurture")
```

## Kenapa multiprocessing

asyncio itu single-threaded. Encoding tuple ke protokol COPY adalah pekerjaan
CPU-bound, jadi enam worker asyncio tetap antre di satu core. Multiprocessing
memberi 2,5–3× throughput di mesin 4 core.

DataFrame **tidak di-pickle** — ditaruh di global sebelum `Pool` dibuat lalu
diwariskan lewat fork copy-on-write. Kalau di-pickle, 24 GB akan disalin ke
tiap proses.

Worker harus berada di level modul karena closure tidak bisa di-pickle.

## Kenapa tanpa primary key

Diganti index composite `(cust_no, pygroup_id)`. `CREATE INDEX` tidak perlu
memvalidasi keunikan sehingga jauh lebih cepat daripada `ADD PRIMARY KEY`,
dan tetap melayani pencarian per nasabah maupun nasabah+pygroup.

Index pada `pygroup_id` sendirian tidak dibuat — cardinality-nya 5–20 dari
ratusan juta baris, jadi planner akan memilih seq scan dan index-nya tidak
pernah terpakai.

Konsekuensinya: duplikat tidak tertolak, dan mode upsert tidak tersedia.

---

# BAGIAN 2 — Skema tabel

## Dipakai bersama semua pyissue

**`pygroup_ref_arg`** — kamus pygroup.

| Kolom | Tipe | Keterangan |
|---|---|---|
| `pygroup_id` | smallint PK | Nomor global lintas pyissue |
| `pyissue` | varchar | nurture, retention, … |
| `pygroup_name` | varchar | Unik bersama `pyissue` |

`pygroup_id` adalah counter global, bukan per-pyissue. Kalau nurture memakai
1–3, retention mulai dari 4. Nama pygroup yang sama di dua pyissue mendapat id
berbeda karena kuncinya `(pyissue, pygroup_name)`.

Pygroup baru didaftarkan otomatis saat muncul di DataFrame — tanpa
`ALTER TABLE`, tanpa ubah kode.

**`pyissue_batch_metadata_arg`** — jejak batch.

| Kolom | Tipe | Keterangan |
|---|---|---|
| `metadata_id` | int identity PK | Satu baris per pemanggilan loader |
| `last_update_dt` | timestamp | Waktu batch diproses |
| `posting_date_key` | int | Tanggal posting |

Gunanya menyimpan kapan batch dijalankan tanpa mengulang tanggal itu di
ratusan juta baris. Barisnya bertambah terus, termasuk dari batch yang datanya
sudah tertimpa.

## Kontrol slot

**`pyissue_slot_control_arg`** — satu baris per pyissue.

| Kolom | Keterangan |
|---|---|
| `pyissue` | PK |
| `active_slot` | `primary` atau `secondary` — yang ditunjuk view |
| `primary_metadata_id` / `secondary_metadata_id` | Batch di tiap slot |
| `primary_rows` / `secondary_rows` | Jumlah baris tiap slot |
| `status` | `loading` · `ok` · `failed` · `rolled_back` |
| `last_error` | Pesan kegagalan terakhir |
| `activated_at` | Kapan tuas terakhir dipindah |

## Per pyissue

```
pyissue_nurture_arg             VIEW → SELECT * FROM <slot aktif>
pyissue_nurture_arg_primary     tabel
pyissue_nurture_arg_secondary   tabel
```

Kolom kedua slot identik:

| Kolom | Tipe |
|---|---|
| `cust_no` | varchar, index |
| `pygroup_id` | smallint, index, FK → `pygroup_ref_arg` |
| `propensity` | float4 |
| `metadata_id` | int, FK → `pyissue_batch_metadata_arg` |

Nama `primary`/`secondary` menunjuk **tabel fisik, bukan status**. Tabel
bernama `primary` tidak selalu yang aktif — cek `active_slot` di tabel kontrol.

Lima pyissue menghasilkan 5 × (2 slot + 1 view) + 3 tabel bersama = 18 objek.

---

# BAGIAN 3 — API

## Konfigurasi

Lihat Bagian 0. API membaca `configs/pg_db_conf.yaml` dan
`configs/api_conf.yaml`; jalur keduanya dilaporkan di `GET /status` field
`config`.

## Menjalankan

### Docker Compose

```bash
cp .env.example .env      # isi PG_HOST, PG_USER, PG_PASSWORD, PG_DATABASE
docker compose up -d api
docker compose logs -f api
```

Tunggu sampai `/health/ready` menjawab 200 — di 47 juta nasabah, membangun
snapshot pertama butuh beberapa menit.

```bash
curl localhost:8000/status | python -m json.tool
```

### Tanpa Docker

```bash
pip install -r requirements.txt
uvicorn propensity_api:app --host 0.0.0.0 --port 8000 \
        --workers 4 --loop uvloop --http httptools --no-access-log
```

**`uvicorn[standard]` bukan opsional.** Tanpanya, uvicorn memakai event loop
asyncio bawaan dan parser HTTP `h11` yang murni Python — biayanya 1–2 ms per
request, beberapa kali lipat dari seluruh handler. Pastikan:

```bash
python -c "import uvloop, httptools; print('ok')"
```

`--no-access-log` mematikan log bawaan uvicorn. Service sudah punya access log
sendiri (`access_log` di `configs/api_conf.yaml`); membiarkan keduanya aktif berarti
dua baris log per request, dan di bawah logging driver json-file Docker
penulisannya sinkron sehingga jadi bottleneck di atas ~1000 rps.

### Jumlah worker

Samakan dengan **jatah vCPU sebenarnya**, bukan core host:

```bash
curl -s localhost:8000/status | grep cpu_quota
```

Container 16 GB di banyak platform hanya diberi 2 vCPU. Menjalankan 4 worker
di 2 core membuat proses berebut, bukan mempercepat.

`serve.py` sudah memakai `cpu_quota` sebagai default, jadi biasanya tidak
perlu diatur. Override dengan `WORKERS` kalau perlu.

### Kenapa `serve.py`, bukan `uvicorn --workers`

`uvicorn --workers N` mem-fork N proses yang **berbagi satu socket listen**.
Tiap koneksi baru jatuh ke worker yang menang balapan `accept()`. Balapan itu
tidak adil — kernel membangunkan waiter yang paling terakhir tidur, dan itu
cenderung worker yang sama.

Dengan klien keep-alive, penugasan itu **permanen**: satu koneksi menempel di
worker yang menerimanya sampai ditutup. Diukur dengan 2500 koneksi keep-alive
di 4 worker:

| | Socket bersama (`uvicorn --workers`) | SO_REUSEPORT (`serve.py`) |
|---|---|---|
| worker 1 | **41,8%** | 26,1% |
| worker 2 | 30,0% | 25,7% |
| worker 3 | 17,7% | 25,1% |
| worker 4 | **10,5%** | 23,1% |

Worker tersibuk memikul **4x** beban yang paling santai. Selama semuanya masih
punya headroom, ini tidak terasa. Begitu yang tersibuk jenuh, ~1.500 koneksi
miliknya mengantre berdetik-detik sementara koneksi di worker lain tetap
dijawab dalam milidetik.

Gejalanya khas dan menyesatkan:

- median tes beban sehat (milidetik), tapi p90/p95 di angka **detik**
- `docker stats` menunjukkan CPU container mentok di ~1 core walau `--workers 4`
- `/status` terlihat sehat — karena `curl` Anda kemungkinan besar mendarat di
  worker yang santai
- tidak ada 503, tidak ada error, tidak ada paket hilang

`serve.py` memberi tiap worker socket-nya sendiri dengan `SO_REUSEPORT`.
Kernel memilih worker dengan hash four-tuple koneksi, jadi pembagiannya rata
dan tetap rata.

Cek pembagiannya sendiri, saat beban penuh:

```bash
for i in $(seq 1 100); do curl -s localhost:8000/status; echo; done \
  | python3 -c '
import json,sys
seen={}
for line in sys.stdin:
    line=line.strip()
    if line:
        d=json.loads(line); seen[d["pid"]]=d["admission"]["served"]
tot=sum(seen.values()) or 1
for pid,n in sorted(seen.items(), key=lambda x:-x[1]):
    print("pid %-7s %6.1f%%" % (pid, n/tot*100))'
```

## Endpoint

| Method | Path | Fungsi |
|---|---|---|
| POST | `/propensity` | Skor satu pygroup untuk sekumpulan nasabah |
| GET | `/pygroups` | Daftar `pygroup_id` yang tersedia |
| GET | `/health/live` | Liveness probe |
| GET | `/health/ready` | Readiness probe — 503 sampai snapshot termuat |
| GET | `/status` | Detail snapshot, untuk monitoring |
| POST | `/admin/refresh` | Paksa cek batch baru; `?force=true` bangun ulang |

`/propensity`, `/pygroups`, dan `/admin/refresh` tunduk pada admission control.
`/status` dan kedua health probe tidak, supaya tetap terbaca saat beban penuh.

Dokumentasi interaktif di `/docs`.

## Request

```json
POST /propensity
{
  "cust_no": ["00000000001", "00000000002", "99999999999"],
  "pygroup_id": 1
}
```

## Response 200

```json
{
  "data": [
    {"cust_no": "00000000001", "propensity": 0.511822},
    {"cust_no": "00000000002", "propensity": 0.950464},
    {"cust_no": "99999999999", "propensity": null}
  ],
  "meta": {
    "pyissue": "nurture",
    "pygroup_id": 1,
    "pygroup_name": "AutomotiveLoan",
    "batch_id": 12,
    "batch_date": "2026-03-27T15:08:12",
    "returned": 3,
    "matched": 2,
    "took_ms": 0.96
  }
}
```

Urutan `data` mengikuti urutan `cust_no` pada request, satu baris per nasabah
yang diminta — termasuk yang tidak ditemukan.

**`propensity=null`** berarti tidak ada skor untuk nasabah itu — entah karena
nasabahnya tidak terdaftar di snapshot, atau terdaftar tapi tidak punya skor
untuk pygroup tersebut. Pastikan tim bisnis paham bahwa `null` bukan `0`.

Kalau perlu tahu berapa yang benar-benar ketemu, pakai `meta.matched`
dibanding `meta.returned`. Field `found` per baris sudah dihapus: `null` sudah
menyampaikan hal yang sama, dan pada request 10.000 nasabah field itu memakan
sekitar sepersepuluh ukuran payload.

`batch_id` menandai versi data. Bila berubah antar request, batch baru sudah
aktif. Slot fisiknya tidak diekspos di sini karena itu detail internal; ada di
`/status` sebagai `source_slot`.

## Kode status

| Kode | `error.code` | Penyebab |
|---|---|---|
| 200 | — | Berhasil |
| 404 | `PYGROUP_NOT_FOUND` | `pygroup_id` tidak dikenal; `details.available` berisi daftar valid |
| 413 | `TOO_MANY_ITEMS` | Melebihi `MAX_ITEMS` |
| 422 | `VALIDATION_ERROR` | Body tidak sesuai skema |
| 503 | `SERVER_BUSY` | Antrean penuh; ada header `Retry-After` |
| 503 | `SNAPSHOT_NOT_READY` | Snapshot belum termuat |
| 500 | `INTERNAL_ERROR` | Tak terduga; korelasikan lewat `request_id` |

Bentuk galat seragam:

```json
{
  "error": {"code": "PYGROUP_NOT_FOUND", "message": "...", "details": {...}},
  "request_id": "6eb1e19ab3d84e47"
}
```

Header `X-Request-ID` dikembalikan di setiap respons. Bila klien mengirimnya,
nilai itu yang dipakai — memudahkan penelusuran lintas layanan.

## Snapshot: apa dan kenapa

Snapshot adalah salinan seluruh isi slot aktif di memori, sebagai dua file
`.npy`:

Elemen ke-n di tiap file pygroup adalah skor nasabah ke-n di array `cust`.
Lookup memakai `np.searchsorted` — binary search vectorized.

Untuk 300 juta baris long: total ~1,2 GB tersebar di file-file pygroup, plus
array cust ~0,2 GB.

**Kenapa ada.** Tanpa snapshot, tiap request harus query Postgres — 50–200 ms
untuk batch besar, dan koneksi database jadi bottleneck saat ribuan user
bersamaan. Dengan snapshot, lookup jadi 1–5 ms tanpa menyentuh database.

**Kenapa aman.** Data cuma berubah sekali sehari saat batch, jadi menyimpan
salinan di memori tidak berisiko basi selama ada deteksi perubahan.

**Satu file per pygroup, bukan satu matriks lebar.** Request selalu meminta
satu pygroup. Kalau semuanya disimpan dalam satu matriks
`[n_cust × n_pygroup]`, membaca satu pygroup berarti mengambil kolom dengan
langkah `n_pygroup × 4` byte — dengan 20 pygroup, tiap nilai berjarak 80 byte,
sehingga satu cache line terbuang per nasabah dan halaman yang tersentuh
tersebar di seluruh 24 GB.

Dipisah, tiap file jadi array kontigu dan request hanya menyentuh satu di
antaranya. Pygroup yang tidak pernah diminta tidak pernah dimuat ke memori
sama sekali — ini yang membuat `mapped_mb` di `/status` jauh lebih besar
daripada memori yang benar-benar terpakai.

Isinya:

```
cust.npy        array cust_no terurut
cust_lut.npy    int32 [span] — cust_no → baris, opsional (lihat lut_max_mb)
pygroup_1.npy   float32 [n_cust]
pygroup_2.npy   float32 [n_cust]
...
meta.json       batch_id, daftar pygroup, jumlah baris
```

**Kenapa ada `cust_lut.npy`.** Binary search butuh `log2(n_cust)` akses memori
yang saling bergantung — 23 pada 10 juta nasabah — dan CPU tidak bisa
menumpuk-tumpuknya karena alamat berikutnya baru diketahui setelah yang
sekarang tiba. Selama arraynya muat di L3 ini murah. Pada 1 juta nasabah,
`cust.npy` cuma 8 MB dan seluruhnya nyaman di cache 33 MB.

Pada 10 juta nasabah `cust.npy` jadi 80 MB, jauh melewati L3, dan hampir semua
dari 23 akses itu turun ke DRAM. Terukur di sini: `row_index` naik dari 19 µs
ke 39 µs — lebih dari separuh seluruh kerja data satu request.

Tabel indeks langsung mengganti semuanya dengan satu akses. Dibangun sekali
oleh loader snapshot, bukan per worker, supaya semua worker mmap satu salinan.

**Kenapa ditulis ke file, bukan langsung di RAM proses.** Supaya semua worker
uvicorn bisa mmap file yang sama secara read-only. Halaman fisiknya dipakai
bersama, jadi 4 worker memakai memori seperti 1 worker tapi punya 4 event loop
di 4 core. Ini yang memungkinkan `--workers >1` tanpa memori berlipat.

**Kenapa bukan Redis/Valkey.** Struktur numpy ~6× lebih hemat memori daripada
key-value store karena tidak ada overhead per-key, dan tidak menambah network
hop maupun komponen yang harus di-approve dan dirawat. Untuk satu instance,
cache eksternal tidak memberi apa-apa.

**Kenapa dua tahap saat membangun.** Daftar `cust_no` unik terurut diambil
dulu untuk menentukan ukuran matriks, baru barisnya di-stream langsung ke
matriks di file. Mengumpulkan semua baris dulu lalu membentuk matriks butuh
~4 GB memori sementara di 300 juta baris.

**Kapan dimuat ulang.** Bukan TTL. Service mem-poll `pyissue_slot_control_arg`;
begitu `active_slot` atau `batch_id` berubah, snapshot baru dibangun lalu
pointer ditukar. Request tetap dilayani dari snapshot lama selama proses
berlangsung, dan rollback ping-pong otomatis ikut terbawa. Ini lebih tepat
daripada TTL 24 jam yang bisa menyajikan data basi berjam-jam kalau batch
selesai lebih awal.

**Saat beberapa worker berjalan**, hanya satu yang boleh membangun. Pemenang
`flock` membangun; yang lain menunggu direktori versi muncul lalu tinggal mmap
tanpa menarik ulang dari Postgres.

**Kalau refresh gagal**, snapshot lama dipertahankan — lebih baik menyajikan
data kemarin daripada membalas 503.

---

# BAGIAN 4 — Stress test

## Jalankan Locust di mesin terpisah

Ini bukan formalitas. Locust dengan 2500 user memakan CPU banyak, dan apa pun
yang ia pakai diambil dari service yang sedang diukur. Menjalankan keduanya
di satu mesin adalah cara paling umum mendapat angka yang menyesatkan.

`docker-compose.yml` sudah memisahkan keduanya dengan alokasi CPU sendiri:

```bash
docker compose --profile load up -d --scale locust-worker=4
```

Buka http://localhost:8089, isi jumlah user dan ramp, jalankan.

Headless:

```bash
docker compose --profile load run --rm locust-master \
  --headless -u 2500 -r 100 -t 60s --csv /results/run
```

Hasilnya tersimpan di `./results/`.

Kalau Locust dijalankan dari mesin fisik lain, arahkan saja host-nya:

```bash
locust -f locustfile.py --host http://<ip-api>:8000 \
       --headless -u 2500 -r 100 -t 60s --csv hasil
```

### Hitung anggaran CPU sebelum menjalankan tes

Container terpisah **tidak** memisahkan CPU. `cpus:` di compose adalah plafon,
bukan jatah — semua container antre di scheduler kernel yang sama. Kalau total
permintaan melebihi jumlah core fisik, generator dan API saling merebut, dan
angka yang keluar tidak mengukur apa pun.

Hitung dulu:

```
rps diminta       = jumlah user ÷ (think time + latency target)
core generator    = rps diminta ÷ kapasitas generator per core
core total        = core generator + core API
```

Kapasitas generator per core berbeda jauh:

| Generator | rps per core | Untuk 6.250 rps |
|---|---|---|
| Locust (Python) | ~600 | **~10 core** |
| k6 (Go) | ~8.000 | **~1 core** |

Jadi 2500 user dengan `wait_time` 0,1–0,5 detik:

```
2500 ÷ (0,3 + 0,1) = 6.250 rps diminta
Locust : 6.250 ÷ 600   ≈ 10 core  + API 4 core = 14 core
k6     : 6.250 ÷ 8.000 ≈  1 core  + API 4 core =  5 core
```

**Di host 8 core, beban itu tidak bisa dibangkitkan dengan Locust.** Yang
terukur adalah langit-langit Locust, bukan API — dan gejalanya menyesatkan:
CPU container API terlihat mentok di satu core, latency naik ke detik, p99
melar ke belasan detik, sementara `/status` tetap melaporkan p99 di bawah
1 ms. Menambah worker Locust justru memperburuk, karena worker tambahan
merebut lebih banyak CPU dari API.

Kalau `nproc` tidak cukup untuk kolom Locust di atas, ada dua jalan: pakai
profil k6, atau jalankan Locust dari mesin lain. Mengecilkan jumlah worker
Locust tidak menolong — yang jadi masalah adalah total biayanya, bukan
pembagiannya.

## JMeter

`jmeter_propensity.jmx` menjalankan profil yang sama dengan locust dan k6:
2500 thread, ramp 100/detik, think time 0,1–0,5 detik, payload 10 `cust_no`,
pygroup acak 1–3.

**Jalankan dari mesin selain server API.** JMeter memakai **satu thread per
virtual user**, jadi 2500 user berarti 2500 thread JVM dan beberapa GB heap —
generator paling berat dari ketiganya. Di host yang sama, ia akan merebut CPU
dari service yang sedang diukur.

```bash
export JVM_ARGS="-Xms2g -Xmx4g"

jmeter -n -t jmeter_propensity.jmx \
       -JHOST=10.0.0.5 -JPORT=8000 \
       -JTHREADS=2500 -JRAMP=25 -JDURATION=145 \
       -l results/jmeter.jtl -e -o results/report
```

`-n` wajib: mode GUI tidak boleh dipakai untuk tes beban. `DURATION` sudah
termasuk ramp, jadi 25 + 120 = 145 untuk steady state dua menit. Laporan HTML
ada di `results/report/index.html`.

| Properti | Default | |
|---|---|---|
| `HOST` / `PORT` | `127.0.0.1` / `8000` | Alamat API |
| `THREADS` | `2500` | Jumlah virtual user |
| `RAMP` | `25` | Detik untuk mencapai `THREADS` |
| `DURATION` | `145` | Total detik, termasuk ramp |
| `MAX_CUST_ID` | `10000000` | Batas atas `cust_no` acak |
| `PYGROUP_MAX` | `3` | `pygroup_id` diacak 1..nilai ini |

`cust_no` dikirim tanpa padding (`"7"`, bukan `"00000000007"`). API
mem-parsingnya dengan `int()`, jadi barisnya sama persis dengan yang dituju
locust dan k6 — hanya body request-nya beberapa byte lebih pendek.

Bandingkan biaya ketiganya sebelum memilih:

| Generator | Model | Biaya untuk 6.250 rps |
|---|---|---|
| k6 | goroutine, Go | **~1 core** |
| Locust | greenlet, Python | ~10 core |
| JMeter | **thread per user**, JVM | ~10 core + beberapa GB heap |

## Profil beban

| Variabel | Default | Keterangan |
|---|---|---|
| `MAX_CUST_ID` | `10000000` | Batas atas cust_no acak; setel sesuai data |
| `PAYLOAD` | `10` | cust_no per request |
| `PYGROUP_IDS` | `1,2,3` | Ambil dari `GET /pygroups` |
| `SLOW_MS` | `2000` | Request lebih lambat dari ini ditandai gagal; `0` mematikan |

Satu Locust worker jalan satu proses single-thread. Untuk menambah kemampuan
generator, tambah replika — bukan CPU per replika.

## Latency terukur (1 core, payload 10)

| Konfigurasi | Per request | Kapasitas/core |
|---|---|---|
| Awal, `BaseHTTPMiddleware` | 844 µs | 1.185 rps |
| ASGI middleware murni | 332 µs | 3.012 rps |
| + `access_log: false` | 254 µs | 3.939 rps |
| + halaman snapshot sudah panas | 148 µs | 6.757 rps |

Kalikan dengan jumlah worker. Empat worker memberi sekitar 15.000–27.000 rps.

Sebagai pembanding, kerja datanya sendiri — `searchsorted`, gather, dan
serialisasi orjson — hanya **35 µs**. Sisanya framework.

Angka ini diukur di lapisan ASGI, tanpa parsing HTTP maupun TCP. Tumpukan
penuh lewat uvicorn akan lebih tinggi, dan seberapa tinggi sangat bergantung
pada ada tidaknya `uvloop` dan `httptools`.

## Menghitung kapasitas yang dibutuhkan

```
rps yang diminta = jumlah user ÷ wait_time rata-rata
core yang perlu  = rps diminta ÷ kapasitas per core
```

Contoh 2500 user, `wait_time` 0,1–0,5 detik (rata-rata 0,3), payload 10,
target 100 ms:

```
2500 ÷ (0,3 + 0,1) = 6.250 rps diminta
6.250 ÷ 3.939      ≈ 1,6 core
```

Dengan 4 worker, target itu tercapai dengan margin. Sebelum optimasi middleware
angkanya `6.250 ÷ 1.185 ≈ 5,3 core` — tidak tercapai dengan 4 worker, dan
itulah kenapa rata-ratanya 2000 ms.

Kalau kapasitas terlampaui, yang terjadi dengan admission control:

| Concurrent | rps sukses | p95 | 503 |
|---|---|---|---|
| 50 | 708 | 106 ms | 0% |
| 300 | 725 | 469 ms | 0% |
| 1.000 | 591 | 1.560 ms | 5% |
| 2.500 | 49 | 4.526 ms | 94% |

Tabel di atas diukur **sebelum** middleware diperbaiki; polanya tetap berlaku,
tapi titik jenuhnya kini jauh lebih tinggi.

Diukur di container 1 core, generator beban berbagi CPU yang sama — anggap
batas bawah. Yang penting bukan angka absolutnya, tapi polanya: sampai titik
tertentu latency naik, lalu request mulai ditolak cepat alih-alih menumpuk.

`/status`, `/health/live`, dan `/health/ready` dikecualikan dari admission,
jadi tetap menjawab saat service sedang menolak beban. Tanpa itu, probe
Kubernetes ikut kena 503 dan pod di-restart justru saat sedang sibuk.

## Membaca hasil Locust

Tiga jenis kegagalan yang artinya berbeda:

| Failure | Arti |
|---|---|
| `shed: server at capacity` | 503 disengaja, API sehat tapi beban melebihi kapasitas |
| `slower than 2000ms` | HTTP 200, cuma lambat. Atur `SLOW_MS` atau matikan dengan `SLOW_MS=0` |
| `ConnectionError`, `RemoteDisconnected` | Masalah sungguhan: backlog penuh, fd habis, atau proses mati |

Yang ketiga yang perlu dikhawatirkan. Dua yang pertama adalah sistem bekerja
sesuai desain di bawah beban berlebih.

## Optimasi yang sudah diterapkan

Semuanya ditemukan lewat pengukuran, bukan tebakan.

**Middleware ditulis sebagai ASGI murni, bukan `@app.middleware("http")`.**
Dekorator itu memakai `BaseHTTPMiddleware`, yang membungkus tiap request dalam
sepasang anyio memory stream. Diukur di service ini pada payload 10, wrapper
itu memakan **664 µs dari 844 µs** — 79% dari total, melawan 35 µs kerja data
sebenarnya. Ditulis ulang sebagai ASGI mentah, throughput per core naik dari
~1.200 menjadi ~5.500 rps.

Pecahan lengkap yang mendasari keputusan itu:

| Lapisan | Per request | Kapasitas/core |
|---|---|---|
| FastAPI + BaseHTTPMiddleware + Pydantic | 844 µs | 1.185 rps |
| FastAPI + Pydantic, tanpa middleware | 180 µs | 5.555 rps |
| FastAPI, body mentah, tanpa middleware | 142 µs | 7.047 rps |
| Starlette murni | 71 µs | 14.147 rps |

Pydantic hanya menyumbang 38 µs, jadi validasinya dipertahankan — di API
perbankan, pesan galat yang jelas lebih berharga daripada 21% throughput.

Tiga hal lain:

**`ORJSONResponse` dikembalikan langsung**, bukan dict biasa. Mengembalikan
dict membuat FastAPI menjalankan `jsonable_encoder` atas seluruh isi lebih
dulu — penelusuran rekursif yang biayanya melampaui serialisasi JSON itu
sendiri. Memberi ~4× perbaikan di payload besar.

**Pembulatan setelah dinaikkan ke float64.** `np.round(float32, 6)`
menghasilkan `0.511821985244751` saat dikonversi ke Python float, sehingga
JSON membengkak dua kali lipat. Lewat float64 hasilnya `0.511822`.

**Konversi list sekali, bukan per elemen.** Mengisi array numpy elemen per
elemen dalam loop Python jauh lebih lambat karena tiap assignment melewati
konversi skalar numpy.

## Tabel indeks langsung menggantikan binary search

Ini yang menghapus tebing 1 juta → 10 juta nasabah.

Rincian satu request pada 10 juta nasabah, 4 proses jalan bersamaan (µs per
request):

| Tahap | Binary search | Tabel indeks |
|---|---|---|
| parse body | 3,9 | 2,5 |
| **`row_index`** | **38,9** | **11,9** |
| gather + round | 19,5 | 13,1 |
| bangun `data` | 8,8 | 5,1 |
| `orjson.dumps` | 2,3 | 1,4 |
| **total kerja data** | **73,4** | **34,1** |

Sebagai pembanding, kerja data yang sama pada 1 juta nasabah dengan binary
search adalah 41,8 µs — jadi 10 juta nasabah dengan tabel indeks sekarang
**lebih cepat daripada 1 juta nasabah sebelumnya**.

Dampaknya ke kapasitas, diukur lewat HTTP penuh di 3 core, 48 koneksi tanpa
think time, 10 juta nasabah:

| Payload | Binary search | Tabel indeks | |
|---|---|---|---|
| 10 cust_no | 17.400 rps | 21.100 rps | +22% |
| 100 cust_no | 7.250 rps | 14.800 rps | +104% |

Makin besar payload makin besar untungnya, karena binary search dibayar per
`cust_no` sementara tabel indeks hampir gratis. Pada `max_items: 10000` selisih
itulah yang menentukan.

Dua perbaikan yang ikut ketemu saat mengukur:

**`warm()` melangkah per halaman, bukan per 4096 elemen.** Stride lama 4096
elemen pada array int64 melompat 32 KB — menyentuh satu halaman dari tiap
delapan, jadi tujuh per delapan `cust.npy` tetap dingin dan baru di-fault saat
request pertama datang. Sekarang stride dihitung dari `itemsize`.

**`cust_no` yang lebih panjang dari int64 tidak lagi jadi HTTP 500.** `int()`
Python tidak punya batas, jadi `cust_no` 30 digit lolos parsing lalu meledak
sebagai `OverflowError` di dalam `np.asarray(..., int64)`. Sekarang dianggap
tidak ketemu, sama seperti `cust_no` asing lainnya.

**`warm()` pada `cust_no` non-numerik.** Kalau `cust_no` mengandung huruf,
array-nya bertipe object dan `.sum()` menyambung semua string jadi satu lalu
`float()` gagal — `refresh` selalu gagal dan snapshot tidak pernah termuat.
Array object sekarang dilewati saat warming.

## API-nya, atau generator bebannya?

Sebelum mengejar latency, pastikan dulu angkanya berasal dari service. Locust
menghabiskan ~1 ms CPU Python per request — lebih besar daripada waktu yang
dipakai API untuk menjawabnya — jadi satu worker Locust mentok di sekitar
600 rps. Empat worker berarti langit-langit ~2.400 rps.

2.500 user dengan `wait_time` 0,1–0,5 detik meminta **~6.250 rps**. Kalau
generatornya cuma sanggup 2.400 rps, selisihnya muncul sebagai waktu tunggu di
sisi Locust dan terbaca sebagai "response time" — padahal API-nya menganggur.

Cara membedakannya:

```bash
curl -s localhost:8000/status | python3 -m json.tool | grep -A6 '"latency"'
```

`/status` melaporkan histogram yang diukur **di dalam** service. Bandingkan
dengan angka Locust:

| Server-side p95 | Locust p95 | Artinya |
|---|---|---|
| ~ sama | ~ sama | API memang bottleneck-nya — optimasi di sini |
| ≪ Locust | jauh lebih besar | Antrian di luar handler: generator, TCP, atau CPU host |

Kalau selisihnya besar, tambah worker Locust (atau pakai profil k6 di
`docker-compose.yml`, yang butuh CPU jauh lebih sedikit untuk beban yang sama)
sebelum menyentuh kode API.

Cek juga `admission` di `/status`. `peak_inflight` yang tetap kecil dan
`shed: 0` berarti request tidak pernah mengantre di service — bukti tambahan
bahwa waktunya habis di tempat lain.

## Ukur lookup-nya langsung: `bench_lookup.py`

Tes beban menaruh banyak hal di antara Anda dan pertanyaan sebenarnya —
generator, jaringan, uvicorn, sisa CPU host. `bench_lookup.py` melewati
semuanya dan mengukur kerja datanya saja, di mesin dan snapshot yang sedang
dipakai:

```bash
docker exec -it propensity-api python bench_lookup.py
```

Contoh keluaran pada 10 juta nasabah, 3 pygroup, payload 10:

```
customers  : 10,000,000
cust_is_int: True
lookup     : lut
mapped     : 229 MB

  row_index       8.3 us
  gather          9.2 us
  build           1.7 us
  TOTAL          19.4 us/request  ->  51,576 rps on one core

cpu burned : 0.1s of 0.1s wall  (103%)
major page faults during the run: 0
```

Pembanding di mesin sehat (satu core, tanpa saingan):

| Konfigurasi | TOTAL per request |
|---|---|
| 10 juta nasabah, `lut`, halaman panas | ~20 µs |
| 10 juta nasabah, `binary_search` | ~33 µs |
| `cust_is_int: False` (cust_no ada hurufnya) | ~4x lebih lambat |

Cara membacanya:

| Hasil | Kesimpulan |
|---|---|
| TOTAL wajar (puluhan µs), tapi API tetap lambat | Waktunya habis **di luar** handler — lanjut ke `/status` |
| TOTAL besar, `cpu burned` ~100% | Mesinnya memang lambat menghitung, atau `lookup: binary_search` |
| TOTAL besar, `cpu burned` jauh di bawah 100%, `major page faults` > 0 | Terblokir baca disk — `snapshot_dir` ada di storage lambat |

Baris terakhir itu yang paling sering jadi jawaban ketika angka beban tidak
masuk akal tapi semua metrik in-process terlihat sehat.

## Satu request, dua sisi: `probe.py`

Tiap response membawa `meta.took_ms` — ukuran server atas request yang sama.
Membandingkannya dengan jam dinding di sisi klien membelah satu request jadi
dua bagian: yang dihabiskan service, dan yang dihabiskan **segala sesuatu di
antaranya**.

Jalankan saat tes beban berlangsung, dari dua tempat:

```bash
# di dalam container — hanya loopback, tanpa veth, bridge, atau NAT
docker exec -it propensity-api python probe.py 200

# dari host atau mesin lain — jalur jaringan penuh
python probe.py 200 http://<server>:8000
```

| Hasil | Kesimpulan |
|---|---|
| Cepat di dalam, lambat di luar | Antreannya di **jalur jaringan container**, bukan aplikasi |
| Lambat di kedua-duanya | Aplikasinya — lanjut ke `workers.py` untuk tahu worker mana dan kenapa |

Tiap kali jalan ada dua pass. `keep-alive` memakai ulang satu koneksi seperti
klien sungguhan; `new conn` membuka koneksi baru tiap request sehingga ikut
menguji jalur `accept()`. Kalau **hanya** pass kedua yang lambat, masalahnya
di pembentukan koneksi, bukan di request-nya.

Contoh saat beban 2500 user, dijalankan di dalam container yang sehat:

```
  keep-alive  client: p50      0.6  p95       1.4  max      11.5 ms
             server: p50    0.060  max     0.150 ms
  new conn   client: p50      0.9  p95      21.8  max     151.1 ms
             server: p50    0.060  max     4.130 ms
```

Handler-nya 0,06 ms di kedua pass. Selisih `new conn` yang lebih besar adalah
biaya membuka koneksi saat 2500 koneksi lain sedang aktif — normal.

## Lihat semua worker sekaligus: `workers.py`

`/status` dijawab oleh worker mana pun yang kebetulan menerima request itu.
Kalau satu worker macet dan sisanya menganggur, satu `curl` hampir pasti
mendarat di yang menganggur dan melaporkan kondisi sehat — gambaran yang
justru salah tepat pada kasus yang perlu didiagnosis.

`workers.py` mengambil sampel cukup banyak untuk melihat semua worker,
menunggu, lalu mengambil sampel lagi dan melaporkan selisihnya. **Jalankan
saat tes beban sedang berlangsung:**

```bash
docker exec -it propensity-api python workers.py 10
```

```
4 worker(s) seen over 11.9s   cpu_quota=4

     pid     req/s    cpu%  lag_avg   lag_max  app_p99  majflt
    3395    2167.2    47.2      1.7      79.3      0.4       0
    3396    1939.3    44.6     1.58      73.3      0.4       0
    3397    2060.6    45.5     1.76     103.6      0.4       0
    3398    2031.3    45.5     1.19      37.9      0.4       0
   total    8198.4   182.7

network namespace over the window:
  retrans_segs+0  listen_overflows+0  listen_drops+0  passive_opens+150
  somaxconn=4096  accept_queue=0
```

Itu contoh yang sehat: beban terbagi rata, CPU terpakai merata, `lag_max`
puluhan milidetik, tidak ada paket hilang.

| Pola | Kesimpulan |
|---|---|
| `lag_max` ribuan ms | Event loop worker itu macet |
| `lag_max` kecil di semua worker | Byte-nya tidak sampai — periksa jaringan, bukan worker |
| Satu pid memegang hampir semua `req/s` | Koneksi tidak terbagi |
| `cpu%` mendekati 100 di satu worker | Worker itu CPU-bound |
| `majflt` naik | Terblokir membaca halaman snapshot dari disk |

Kedua alat ini ikut dalam image justru karena di banyak deployment tidak ada
Python di luar container untuk menjalankannya.

## Kalau `/status` bilang sehat tapi klien bilang lambat

Histogram `latency` mulai menghitung **saat request sampai di aplikasi ASGI**.
Request yang masih mengantre di kernel — belum di-`accept()`, atau sudah
di-accept tapi worker-nya sedang sibuk mengerjakan yang lain — tidak terlihat
sama sekali. Itu sebabnya service bisa melaporkan p99 0,2 ms sementara klien
menunggu detik, dan kenapa `queue_timeout_ms` tidak menolong: admission
control cuma menjaga antrean **di dalam** aplikasi.

Tiga field di `/status` menutup celah itu:

| Field | Artinya |
|---|---|
| `event_loop.avg_ms` / `max_ms` | Seberapa telat event loop menjalankan timer yang sudah jatuh tempo |
| `accept_queue` | Koneksi yang belum di-`accept()` worker mana pun |
| `process.cpu_seconds` / `major_faults` | CPU yang benar-benar terbakar, dan page fault yang menyentuh disk |

**`event_loop` yang paling menentukan.** Loop hanya bisa telat kalau worker
sedang sibuk atau terblokir. Diukur pada beban 2500 user, 10 juta nasabah:

| Kondisi | `latency.p99` | `event_loop.avg` | `event_loop.max` | avg klien |
|---|---|---|---|---|
| 3 worker, 3 core | 0,2 ms | 1,11 ms | 25,8 ms | 1,8 ms |
| 1 worker, 1 core | 0,2 ms | **10,88 ms** | **365,9 ms** | 8,0 ms |

`latency.p99` identik di kedua kondisi. Hanya `event_loop` yang membedakan.

Cara membacanya:

| `event_loop` | `cpu_seconds` naik | `major_faults` naik | Kesimpulan |
|---|---|---|---|
| rendah (< 2 ms) | tidak | tidak | Worker menganggur — antrean di luar proses: generator, jaringan, atau CPU host direbut proses lain |
| tinggi | ya | tidak | Worker CPU-bound — tambah worker atau core |
| tinggi | tidak | **ya** | Worker terblokir baca disk — snapshot tidak panas, atau `snapshot_dir` di storage lambat |

### Kalau semua metrik di atas sehat tapi klien tetap lambat

Sisa satu kemungkinan: **request-nya tidak pernah sampai.** Paket yang
di-drop menunggu timer retransmit TCP — 1 detik untuk percobaan pertama,
lalu 2, 4, 8 detik. Rata-rata klien di atas 1 detik dengan p99 belasan detik
adalah bentuk khas timer itu, bukan bentuk kode yang lambat.

Service tidak bisa melihatnya karena request-nya memang belum ada. Field
`net` di `/status` menghitungnya dari network namespace container:

| Field | Naik ketika |
|---|---|
| `listen_overflows` / `listen_drops` | Accept queue penuh — koneksi ditolak diam-diam |
| `retrans_segs` | Paket hilang di jalur mana pun |
| `somaxconn` | Bukan penghitung: plafon keras accept queue |

Semuanya kumulatif sejak container start, jadi **baca sebelum dan sesudah
tes lalu bandingkan selisihnya**:

```bash
curl -s localhost:8000/status | python3 -c 'import json,sys;print(json.load(sys.stdin)["net"])'
```

Diukur dengan `--backlog` sengaja dikecilkan ke 16, beban 2500 user:

| `--backlog` | avg klien | p99 | `retrans_segs` naik |
|---|---|---|---|
| 4096 | 1,6 ms | 23,6 ms | 0 |
| 128 | 0,9 ms | 7,1 ms | 0 |
| **16** | **14,7 ms** | **363,8 ms** | **407** |

API-nya identik di ketiga baris dan sama-sama menganggur. Di loopback
penaltinya kecil; lewat bridge network Docker dengan veth dan iptables,
tiap drop membayar RTO penuh 1 detik.

Kalau `listen_overflows` naik: plafonnya `min(uvicorn --backlog,
net.core.somaxconn)`. `somaxconn` default 128 di kernel lama, dan uvicorn
`--backlog 4096` tidak menolong kalau kernel memotongnya di 128.

Kalau `retrans_segs` naik tanpa `listen_overflows`: kehilangan paket di
jalur, bukan di accept queue. Curigai tabel conntrack penuh —
`dmesg | grep -i conntrack` akan menyebut `table full, dropping packet`.

Dua hal yang mudah salah saat membacanya:

**Ambil saat beban penuh.** Dengan ramp 100 user/detik, 2500 user baru lengkap
pada detik ke-25. Angka yang diambil sebelum itu menggambarkan tes yang belum
berjalan — dan ini berlaku untuk laporan Locust juga, bukan cuma `/status`.

**`accept_queue` hanya menghitung pembentukan koneksi, bukan request.** Klien
yang memakai keep-alive di-accept sekali lalu mengantre di buffer socket, yang
kedalamannya tidak diekspos kernel. Pada beban seperti itu `accept_queue` tetap
0 walau service kewalahan — pakai `event_loop`.

---

# BAGIAN 5 — Operasional

## Deteksi data basi

Kegagalan batch tidak mengunci pipeline — run berikutnya tetap jalan. Tapi
sistem bisa menyajikan data lama berhari-hari tanpa ada yang sadar.

```sql
SELECT pyissue, status, activated_at, now() - activated_at AS umur
FROM   daropis_schema.pyissue_slot_control_arg
WHERE  status <> 'ok'
   OR  activated_at < now() - interval '36 hours';
```

Baris yang muncul berarti data yang disajikan lebih tua dari satu siklus batch.

## Status `loading` yang menggantung

Bila job mati mendadak, status bisa tertinggal di `loading`. Tidak berbahaya —
view tidak pernah dipindah, dan run berikutnya menimpanya. Tapi `loading` yang
bertahan lebih dari beberapa jam layak jadi alert.

## API tidak ikut batch terbaru

Cek `/status`:

- `last_error` terisi → refresh gagal, snapshot lama dipertahankan
- `batch_id` tidak berubah → poller belum jalan; picu `POST /admin/refresh`
- `mapped_mb` jauh di atas RAM container → normal; itu ukuran yang
  dipetakan, bukan yang residen. Halaman baru dimuat saat disentuh

## Urutan pemuatan antar pyissue

Muat pyissue **satu per satu, jangan paralel**. Penomoran `pygroup_id`
dihitung di sisi Python, sehingga dua proses bersamaan bisa berebut nomor yang
sama. `ON CONFLICT DO NOTHING` mencegah error, tapi salah satu pygroup jadi
tidak terdaftar dan COPY-nya gagal di FK.

Kalau nanti perlu paralel, penomorannya harus diganti dengan `SEQUENCE`
Postgres.

## Verifikasi setelah load

```sql
-- slot mana yang aktif dan versi berapa
SELECT * FROM daropis_schema.pyissue_slot_control_arg;

-- view menunjuk ke tabel mana
SELECT pg_get_viewdef('daropis_schema.pyissue_nurture_arg'::regclass, true);

-- semua baris berasal dari satu batch?
SELECT metadata_id, count(*) FROM daropis_schema.pyissue_nurture_arg
GROUP BY metadata_id;
```

Query terakhir berguna untuk memastikan batch benar-benar full refresh. Kalau
muncul lebih dari satu `metadata_id`, ada baris sisa batch lama.


docker compose up -d api
docker compose --profile load up -d locust-master locust-worker --scale locust-worker=4

