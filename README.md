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
| `skema_tabel.html` | Diagram semua tabel |
| `pingpong_diagram.html` | Diagram mekanisme ping-pong |

Kebutuhan: `asyncpg`, `pandas`, `numpy`, `pyarrow`, `pyyaml`, `fastapi`,
`uvicorn`, `orjson`, `locust`.

---

# BAGIAN 0 — Konfigurasi

Tiga file YAML terpisah, masing-masing dibaca sendiri:

| File | Dibaca oleh | Env override |
|---|---|---|
| `pg_db_conf.yaml` | loader + API | `PG_<KEY>` |
| `api_conf.yaml` | API | `API_<KEY>` |
| `loader_conf.yaml` | loader | `LOADER_<KEY>` |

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
`loader_conf.yaml` — kalau beda, API akan mencari view yang tidak pernah dibuat
loader.

### `poll_seconds` — default `300`, minimal `10`

Selang pengecekan `pyissue_slot_control_arg` untuk batch baru. Biaya tiap poll
cuma satu query ringan ke satu baris.

Turunkan ke `60` kalau kamu ingin rollback cepat terlihat di API. Naikkan ke
`900` kalau batch memang cuma sekali sehari dan koneksi database mahal.

Ini **bukan TTL cache** — snapshot tidak kedaluwarsa. Yang dicek cuma "apakah
`batch_id` berubah". Kalau batch gagal berhari-hari, API tetap menyajikan data
lama tanpa membangun ulang apa pun.

### `max_items` — default `5000`

Batas `cust_no` per request. Lebih dari itu dibalas `413 TOO_MANY_ITEMS`.

Ini yang paling berpengaruh ke stabilitas saat beban tinggi. Satu request
memblokir satu worker selama pemrosesannya, jadi:

| `max_items` | Waktu per request | Efek |
|---|---|---|
| 1.000 | ~2 ms | Aman, klien harus memecah lebih sering |
| 5.000 | ~5 ms | Default |
| 20.000 | ~20 ms | Worker tersendat, p99 melar |
| 100.000 | ~100 ms | Satu request bisa mencekik seluruh worker |

Naikkan hanya kalau kamu sudah mengukur dan tahu profil bebannya.

### `fetch_chunk` — default `1000000`

Baris yang diambil per round-trip saat membangun snapshot. Hanya berpengaruh
saat startup dan refresh, tidak menyentuh jalur request.

Turunkan ke `250000` kalau memori saat build terasa sesak; naikkan kalau
jaringan ke database lambat dan kamu ingin round-trip lebih sedikit.

### `snapshot_dir` — default `/dev/shm`

Lokasi file snapshot. `/dev/shm` adalah tmpfs, jadi isinya murni RAM dan semua
worker uvicorn bisa mmap halaman yang sama.

**Docker membatasi `/dev/shm` ke 64 MB secara default.** Wajib jalankan dengan
`--shm-size=8g`. Kalau ruangnya di bawah 256 MB, service otomatis pindah ke
`snapshot_fallback` sambil mencatat peringatan. Cek `GET /status` field
`shared_memory` untuk memastikan.

### `snapshot_fallback` — default `/tmp`

Dipakai bila `/dev/shm` terlalu kecil. Masih dibagi antar worker lewat page
cache, tapi akses pertama kena disk. Berfungsi, hanya lebih lambat.

### `log_level` — default `INFO`

`INFO` mencatat tiap request satu baris beserta `request_id` dan durasi.
Naikkan ke `WARNING` kalau volume log jadi masalah — tapi kamu kehilangan jejak
untuk korelasi saat ada keluhan.

---

## `configs/loader_conf.yaml`

### `view_pattern` — default `pyissue_{pyissue}_arg`

Menentukan nama view **dan** tabel fisik: `<view>_primary` dan
`<view>_secondary`. Harus sama dengan nilai di `api_conf.yaml`.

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
                      n_processes=8)       # menimpa loader_conf.yaml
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

Lihat Bagian 0. API membaca `pg_db_conf.yaml` dan `api_conf.yaml`; jalur
keduanya dilaporkan di `GET /status` field `config`.

## Menjalankan

```bash
uvicorn propensity_api:app --host 0.0.0.0 --port 8000 --workers 4
```

```bash
docker run --shm-size=8g -m 16g \
  -v /path/to/configs:/app/configs \
  -e PG_PASSWORD="$PG_PASSWORD" \
  -e API_PYISSUE=nurture \
  -p 8000:8000 propensity-api
```

Mount direktori config, dan kirim password lewat env agar tidak ikut ke dalam
image.

`--shm-size` **wajib**. Default Docker hanya 64 MB dan snapshot tidak akan
muat; service akan jatuh ke `/tmp` sambil mencatat peringatan — tetap
berfungsi, hanya lebih lambat saat awal.

Jumlah worker sebaiknya sama dengan jatah vCPU. Cek lewat `GET /status` field
`cpu_quota` — `os.cpu_count()` melaporkan core host, bukan jatah cgroup.

## Endpoint

| Method | Path | Fungsi |
|---|---|---|
| POST | `/propensity` | Skor satu pygroup untuk sekumpulan nasabah |
| GET | `/pygroups` | Daftar `pygroup_id` yang tersedia |
| GET | `/health/live` | Liveness probe |
| GET | `/health/ready` | Readiness probe — 503 sampai snapshot termuat |
| GET | `/status` | Detail snapshot, untuk monitoring |
| POST | `/admin/refresh` | Paksa cek batch baru; `?force=true` bangun ulang |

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
    {"cust_no": "00000000001", "found": true,  "propensity": 0.511822},
    {"cust_no": "00000000002", "found": true,  "propensity": 0.950464},
    {"cust_no": "99999999999", "found": false, "propensity": null}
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

**`found=false`** berarti nasabah tidak terdaftar di snapshot.
**`propensity=null` saat `found=true`** berarti nasabah terdaftar namun tidak
punya skor untuk pygroup itu. Dua hal yang berbeda — pastikan tim bisnis paham
bedanya, dan bahwa `null` bukan `0`.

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

```
cust.npy     array cust_no TERURUT      (int64 bila numerik)
matrix.npy   matriks float32 [n_cust × n_pygroup]
```

Baris ke-n di matriks adalah skor nasabah ke-n di array `cust`. Lookup memakai
`np.searchsorted` — binary search vectorized.

Untuk 300 juta baris long: matriks ~1,2 GB + array cust ~0,2 GB.

**Kenapa ada.** Tanpa snapshot, tiap request harus query Postgres — 50–200 ms
untuk batch besar, dan koneksi database jadi bottleneck saat ribuan user
bersamaan. Dengan snapshot, lookup jadi 1–5 ms tanpa menyentuh database.

**Kenapa aman.** Data cuma berubah sekali sehari saat batch, jadi menyimpan
salinan di memori tidak berisiko basi selama ada deteksi perubahan.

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

```bash
MAX_CUST_ID=200000 PAYLOAD=100 PYGROUP_IDS=1,2,3 \
locust -f locustfile.py --host http://localhost:8000 \
       --headless -u 1500 -r 100 -t 15s --csv hasil
```

Jalankan Locust dari mesin terpisah. Bila satu mesin dengan API, angkanya
mencerminkan keduanya sekaligus.

## Latency terukur (1 core)

| Payload | Latency | Kapasitas |
|---|---|---|
| 10 | 1,3 ms | ~790 rps |
| 100 | 1,4 ms | ~740 rps |
| 1.000 | 2,2 ms | ~460 rps |
| 5.000 | 5,4 ms | ~180 rps |

Kalikan dengan jumlah worker untuk perkiraan kapasitas total. Dengan 4 worker
dan payload 100, sekitar 3.000 rps.

**Ukuran payload jauh lebih menentukan daripada jumlah user.** 1500 user ×
payload 10 butuh kapasitas yang sangat berbeda dari 1500 user × payload 5000.

## Optimasi yang sudah diterapkan

Tiga hal ini ditemukan lewat pengukuran, bukan tebakan:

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
- `shared_memory: false` → `--shm-size` kurang, snapshot jatuh ke disk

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
