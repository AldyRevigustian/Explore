# Propensity Store

Pipeline skor propensity: dari DataFrame hasil model ke PostgreSQL dengan
ping-pong slot, lalu dilayani lewat REST API.

```
model (DataFrame wide)
        │
        ▼
pingpong_loader.py ──► PostgreSQL ──► fetcher.py ──► volume .npy ──► propensity_api.py ──► tim bisnis
                       2 slot + view   bangun npy    current.json     mmap, read-only
```

Dua container: **fetcher** menarik data dari Postgres dan menulis file `.npy`,
**api** cuma membaca volume itu. Pemisahan ini yang membuat build — query,
numpy, warming — tidak pernah menahan request.

| Berkas | Isi |
|---|---|
| `config.py` | Pembaca tiga file YAML di bawah |
| `configs/pg_db_conf.yaml` | Koneksi database |
| `configs/api_conf.yaml` | Setelan API + fetcher |
| `configs/loader_conf.yaml` | Setelan loader |
| `pingpong_loader.py` | Muat batch ke slot inaktif, aktifkan lewat view swap, rollback |
| `fetcher.py` | Service pembangun snapshot: Postgres → `.npy` + `current.json` |
| `snapshot.py` | Format snapshot yang dipakai bersama fetcher dan API |
| `propensity_api.py` | FastAPI, mmap snapshot, tanpa koneksi database |
| `requirements.txt` | Dependensi Python |
| `Dockerfile.api` | Image API |
| `Dockerfile.fetcher` | Image fetcher |
| `serve.py` | Entrypoint API: satu socket SO_REUSEPORT per worker |
| `docker-compose.yml` | fetcher, API, dan loader |
| `skema_tabel.html` | Diagram semua tabel |
| `pingpong_diagram.html` | Diagram mekanisme ping-pong |

Kebutuhan: `asyncpg`, `pandas`, `numpy`, `pyarrow`, `pyyaml`, `fastapi`,
`uvicorn`, `orjson`.

---

# BAGIAN 0 — Konfigurasi

Tiga file YAML terpisah, masing-masing dibaca sendiri:

| File | Dibaca oleh |
|---|---|
| `configs/pg_db_conf.yaml` | loader + fetcher |
| `configs/api_conf.yaml` | API + fetcher |
| `configs/loader_conf.yaml` | loader |

**Tidak ada variabel lingkungan sama sekali.** Semua setelan, kredensial
termasuk, dibaca dari ketiga file itu. `docker-compose.yml` me-mount
`./configs` ke dalam kedua container sebagai read-only, jadi mengubah setelan
berarti mengedit file lalu `docker compose restart` — tidak ada nilai yang
tersembunyi di compose, shell, atau image.

Pencariannya: argumen eksplisit ke `load_*_config()` → `./configs/` →
`/home/cdsw/configs/`.

API tidak lagi menyentuh database, jadi container `api` sebenarnya hanya
butuh `api_conf.yaml`.

Kalau file hilang atau ada key yang kurang, fungsinya gagal saat start dengan
pesan yang menyebut file dan key mana — bukan diam-diam pakai default.

## `configs/pg_db_conf.yaml`

Dibaca loader dan fetcher; API tidak pernah menyentuh database.

| Key | Contoh | Keterangan |
|---|---|---|
| `host` | `10.20.30.40` | Host PostgreSQL |
| `port` | `5432` | |
| `user` | `svc_daropis` | |
| `password` | `s3cret` | File ini memegang password |
| `database` | `daropis` | |
| `schema` | `daropis_schema` | Semua tabel dibuat di sini |

File ini memegang kredensial, jadi yang dipakai di produksi adalah file yang
di-mount dari luar image — bukan yang ada di repo. Tambahkan salinan aslinya
ke `.gitignore` server.

---

## `configs/api_conf.yaml`

### `pyissue` — default `nurture`

Menentukan pyissue mana yang dilayani proses ini. **Satu proses hanya melayani
satu pyissue.** Untuk retention, jalankan pasangan container terpisah dengan
direktori config sendiri yang berisi `pyissue: retention`.

Nilainya juga menentukan view yang dibaca dan baris mana di
`pyissue_slot_control_arg` yang di-poll.

### `view_pattern` — default `pyissue_{pyissue}_arg`

Pola nama view. `{pyissue}` diganti nilai di atas. Ubah hanya kalau konvensi
penamaan tabel berubah, dan **harus sama persis** dengan `view_pattern` di
`configs/loader_conf.yaml` — kalau beda, fetcher akan mencari view yang tidak
pernah dibuat loader.

### `poll_seconds` — default `300` (fetcher)

Selang **fetcher** mengecek `pyissue_slot_control_arg` untuk batch baru. Biaya
tiap poll cuma satu query ringan ke satu baris.

Turunkan ke `60` kalau kamu ingin rollback cepat sampai ke API. Naikkan ke
`900` kalau batch memang cuma sekali sehari dan koneksi database mahal.

Ini **bukan TTL cache** — snapshot tidak kedaluwarsa. Yang dicek cuma "apakah
`last_update_dt` slot aktif berubah". Kalau batch gagal berhari-hari, API tetap
menyajikan data lama tanpa membangun ulang apa pun.

### `watch_seconds` — default `2` (API)

Selang **API** membaca `current.json` di volume bersama. Ini jeda maksimum
antara fetcher selesai menulis `.npy` dan API menyajikannya.

Biayanya satu `read()` file kecil per worker per interval, jadi `1` pun aman.
Yang mahal bukan pengecekannya, tapi `warm_snapshot` setelah versi memang
berganti.

### `keep_per_slot` — default `1` (fetcher)

Berapa versi terbaru yang disimpan **per slot** sebelum fetcher menghapusnya.

Contoh dengan nilai `1`. Di disk ada:

```
v_primary_20260901100000     ← sedang disajikan
v_secondary_20260831100000
```

Nama versinya `v_<slot>_<last_update_dt>`. Batch baru masuk ke slot primary.
Fetcher membangunnya di `.tmp`, me-rename begitu semua `.npy` selesai, menulis
`current.json`, lalu menghapus versi primary yang lama:

```
v_secondary_20260831100000   ← target rollback, tetap disimpan
v_primary_20260902100000     ← sedang disajikan
```

Per slot, bukan total: ping-pong bisa rollback ke slot sebelah, dan versi itu
harus masih ada di disk saat itu terjadi. Naikkan ke `2` kalau kamu ingin bisa
mundur dua batch; tiap versi memakan ruang sebesar satu snapshot penuh.

Penghapusan aman walau API sedang mmap direktori itu — di Linux inode-nya
hidup sampai API melepasnya — dan fetcher tidak pernah menghapus versi yang
ditunjuk `current.json`.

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

Angka di atas diukur pada 10 juta nasabah; di 50 juta, payload 10.000 ada di
kisaran 8–14 ms. Lihat BAGIAN 4.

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

### `snapshot_dir` — default `/data/snapshots`

Lokasi file snapshot, **harus direktori yang sama untuk fetcher dan API**. Di
`docker-compose.yml` keduanya diarahkan ke `/data/snapshots`, sebuah named
volume; API me-mount-nya `:ro` karena cuma fetcher yang menulis.

Setiap worker uvicorn mmap file yang sama, jadi kernel menyimpan satu set
halaman di page cache dan membagikannya ke semua worker — ini berlaku di
filesystem biasa, bukan hanya tmpfs. Syaratnya cuma bisa ditulis dan cukup
besar untuk menampung `keep_per_slot` versi per slot.

Akses pertama membaca dari disk; setelah itu melayani dari page cache.
`warm_snapshot` menyentuh semua halaman saat startup supaya request pertama
tidak menanggung biaya itu.

### `log_dir` — default `/var/log/propensity`

Kosongkan kalau log cukup ke stdout. Kalau diisi, **satu file per hari** untuk
seluruh worker API, plus satu untuk fetcher. File yang sama disambung kalau
service di-restart:

```
20260814_api.log        ← semua worker menulis ke sini
20260814_fetcher.log
20260815_api.log        ← file baru otomatis lewat tengah malam
```

Semua worker menulis ke inode yang sama dengan `O_APPEND` dan tanpa buffer,
jadi tiap baris masuk dalam satu `write()` dan tidak pernah terpotong di
tengah oleh worker lain. Diuji dengan 4 worker dan 400 request: 436 baris,
nol baris rusak. Pemiliknya dikenali dari `[pid ...]` di tiap baris.

### `log_per_worker` — default `false`

Nyalakan untuk kembali ke satu file per worker (`20260814_w0.log`,
`20260814_w1.log`, …). Gunanya hanya satu: **saat `access_log` menyala**. File
terpisah boleh di-buffer, file bersama tidak — dan buffer itu yang membuat
logging per-request murah.

Terukur di 4 worker, payload 2, 32 koneksi keep-alive:

| | rps |
|---|---|
| `access_log: false`, satu file | 11.804 |
| `access_log: true`, satu file | 8.994 |
| `access_log: true`, file per worker | 10.048 |

Dengan `access_log: false` — setelan produksi — berbagi file tidak berbiaya
sama sekali, karena tidak ada baris per request untuk ditulis. Service juga
memperingatkan saat startup kalau `access_log` menyala sementara filenya
masih dibagi.

Proses yang tidak menulis apa pun tidak membuat file sama sekali — ini penting
karena healthcheck `python fetcher.py --check` jalan tiap 15 detik. Sebelumnya
tiap pemanggilan membuat file bertimestamp sendiri, jadi direktori log penuh
ratusan file kosong.

**`docker logs` tetap jalan.** Mengisi `log_dir` tidak membuat container jadi
bisu:

| | stdout (`docker logs`) | file harian |
|---|---|---|
| fetcher | semua baris | semua baris |
| api — startup, snapshot berganti | — | ya |
| api — per request (`access_log`) | — | ya |
| api — WARNING dan ERROR | ya | ya |

Fetcher menulis beberapa baris per siklus, jadi tidak ada alasan menahannya.
API menahan baris per-request karena justru itu yang dulu menaruh semua worker
di satu pipe bersama; yang perlu perhatian tetap muncul di `docker logs`.

```bash
docker compose logs -f fetcher      # progres build, per tahap
docker compose logs -f api          # hanya masalah
tail -f logs/20260814_api.log       # semua baris, termasuk per request
```

Di container, `log_dir` sudah menunjuk `/var/log/propensity` dan
`docker-compose.yml` me-mount `./logs` ke sana.

Tulisannya di-buffer OS dan di-flush tiap 2 detik, jadi tidak ada `write()`
per request. Konsekuensinya beberapa baris terakhir bisa hilang kalau proses
dibunuh paksa (`kill -9`); `docker stop` yang mengirim SIGTERM tetap
menuntaskan buffer.

### `access_log` — default `false`

Satu baris log per request berisi `request_id`, status, dan durasi.

**Defaultnya mati, dan ini bukan sekadar penghematan kecil.** Angka lama di
dokumen ini — "20–30%, 332 µs versus 254 µs" — diukur dengan log disalurkan
ke file lokal yang cepat. Di container angkanya sama sekali berbeda:

| | Throughput |
|---|---|
| `access_log: true`, tanpa `log_dir` | **~1.000 rps** |
| `access_log: false` | **~16.000 rps** |
| `access_log: true` + `log_dir` | ~20–50% di bawah baseline |

Dua baris pertama diukur di produksi, 10 juta nasabah, 2500 concurrent user.

**Dengan `log_dir` terisi, access_log aman dinyalakan.** Tiap worker punya
file sendiri, jadi tidak ada lock bersama; sisa biayanya tinggal kerja
formatting per baris.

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

**`pyissue_batch_metadata_arg`** — kapan isi tiap slot terakhir dimuat.

| Kolom | Tipe | Keterangan |
|---|---|---|
| `metadata_id` | int PK | **Dua baris tetap per pyissue**, satu per slot |
| `last_update_dt` | timestamp | Kapan slot itu terakhir dimuat |
| `posting_date_key` | int | Tanggal posting batch itu |

**Barisnya tidak bertambah.** Job jalan tiap hari, jadi satu baris per
pemanggilan akan menumpuk tanpa henti. Sekarang tiap pyissue memegang dua
`metadata_id` tetap — nurture 1 dan 2, pyissue berikutnya 3 dan 4, dan
seterusnya — dan tiap load menimpa baris milik slot yang ditulisnya.

Barisnya **didaftarkan DBA**, sama seperti `pygroup_ref_arg`. Loader tidak
membuatnya dan tidak menebak nomornya; ia membaca
`primary_metadata_id`/`secondary_metadata_id` di tabel kontrol, lalu berhenti
kalau kosong:

```
daropis_schema.pyissue_slot_control_arg has no primary_metadata_id for
pyissue 'nurture'. Register one metadata row per slot and record their ids
there first.
```

Pendaftarannya sekali saja, sebelum loader pertama kali dipakai. Contoh untuk
tiga pyissue — nurture, realtimeoffer, sales — dengan penomoran 2N−1 dan 2N:

```sql
BEGIN;

-- 1. dua baris metadata per pyissue
INSERT INTO daropis_schema.pyissue_batch_metadata_arg
       (metadata_id, last_update_dt, posting_date_key)
VALUES (1, now(), 0),      -- nurture        primary
       (2, now(), 0),      -- nurture        secondary
       (3, now(), 0),      -- realtimeoffer  primary
       (4, now(), 0),      -- realtimeoffer  secondary
       (5, now(), 0),      -- sales          primary
       (6, now(), 0)       -- sales          secondary
ON CONFLICT (metadata_id) DO NOTHING;

-- 2. baris kontrol per pyissue, kalau loader belum pernah jalan
INSERT INTO daropis_schema.pyissue_slot_control_arg (pyissue, status)
VALUES ('nurture', 'init'), ('realtimeoffer', 'init'), ('sales', 'init')
ON CONFLICT (pyissue) DO NOTHING;

-- 3. ikat id itu ke slotnya
UPDATE daropis_schema.pyissue_slot_control_arg c
   SET primary_metadata_id   = v.p,
       secondary_metadata_id = v.s
  FROM (VALUES ('nurture', 1, 2),
               ('realtimeoffer', 3, 4),
               ('sales', 5, 6)) AS v(pyissue, p, s)
 WHERE c.pyissue = v.pyissue;

-- 4. majukan identity supaya insert manual di masa depan tidak bentrok
SELECT setval(pg_get_serial_sequence('daropis_schema.pyissue_batch_metadata_arg',
                                     'metadata_id'), 6, true);
COMMIT;
```

Aman dijalankan ulang: `ON CONFLICT DO NOTHING` membuat baris yang sudah ada
tidak tertimpa, jadi `last_update_dt` batch yang sedang aktif tidak hilang.
Verifikasinya:

```sql
SELECT pyissue, primary_metadata_id, secondary_metadata_id
FROM   daropis_schema.pyissue_slot_control_arg ORDER BY 2;
```

```
    pyissue    | primary_metadata_id | secondary_metadata_id
---------------+---------------------+-----------------------
 nurture       |                   1 |                     2
 realtimeoffer |                   3 |                     4
 sales         |                   5 |                     6
```

Konsekuensinya, riwayat batch tidak tersimpan lagi — yang ada hanya keadaan
terakhir tiap slot. `last_update_dt` jadi satu-satunya penanda "data ini versi
kapan", dan itulah yang dipakai fetcher untuk tahu ada batch baru.

## Kontrol slot

**`pyissue_slot_control_arg`** — satu baris per pyissue.

| Kolom | Keterangan |
|---|---|
| `pyissue` | PK |
| `active_slot` | `primary` atau `secondary` — yang ditunjuk view |
| `primary_metadata_id` / `secondary_metadata_id` | `metadata_id` tetap milik tiap slot; diisi DBA |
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
| `metadata_id` | int, FK → `pyissue_batch_metadata_arg`; tetap per slot |

Nama `primary`/`secondary` menunjuk **tabel fisik, bukan status**. Tabel
bernama `primary` tidak selalu yang aktif — cek `active_slot` di tabel kontrol.

Lima pyissue menghasilkan 5 × (2 slot + 1 view) + 3 tabel bersama = 18 objek.

---

# BAGIAN 3 — API

## Konfigurasi

Lihat Bagian 0. API hanya membaca `configs/api_conf.yaml`; fetcher membaca itu
plus `configs/pg_db_conf.yaml`. Jalur config API dilaporkan di `GET /status`
field `config`.

## Menjalankan

### Docker Compose

```bash
# isi configs/pg_db_conf.yaml (host, user, password, database, schema)
docker compose up -d
docker compose logs -f fetcher
```

`docker compose up -d` menghidupkan **fetcher dulu**. Container `api` menunggu
`depends_on: fetcher: condition: service_healthy`, dan healthcheck fetcher
adalah `python fetcher.py --check` — exit 0 baru saat `current.json` menunjuk
versi yang `.npy`-nya lengkap. Jadi API tidak pernah start tanpa data.

Snapshot pertama di 47 juta nasabah butuh beberapa menit; `start_period`
fetcher disetel 1 jam supaya build panjang tidak dianggap gagal.

```bash
docker compose exec fetcher python fetcher.py --check   # versi yang aktif
curl localhost:8000/status | python -m json.tool
```

### Tanpa Docker

Dua proses, dua terminal, dijalankan dari direktori yang berisi `configs/`.
Ubah dulu `snapshot_dir` dan `log_dir` ke path yang ada di mesin itu —
defaultnya menunjuk ke dalam container:

```bash
pip install -r requirements.txt
python fetcher.py                 # atau: python fetcher.py --once
python serve.py
```

`serve.py` mengambil host, port, dan jumlah worker dari `api_conf.yaml`.
Kalau mau langsung ke uvicorn (satu worker, tanpa SO_REUSEPORT):

```bash
uvicorn propensity_api:app --host 0.0.0.0 --port 8000 \
        --loop uvloop --http httptools --no-access-log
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

`workers: 0` di `api_conf.yaml` berarti ikut `cpu_quota`, jadi biasanya tidak
perlu diatur. Isi angka kalau mau menguncinya.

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

`batch_id` menandai slot mana yang dilayani (tetap per slot), sedangkan
`batch_date` menandai versi datanya. Bila `batch_date` berubah antar request,
batch baru sudah aktif. Slot fisiknya tidak diekspos di sini karena itu detail internal; ada di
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

Snapshot adalah salinan seluruh isi slot aktif sebagai file `.npy` yang
di-mmap: satu daftar `cust_no` terurut dan satu file per pygroup.

Baris ke-n di tiap file pygroup adalah skor nasabah ke-n di `cust.npy`. Jadi
lookup selalu dua langkah: cari nomor barisnya, lalu ambil nilai di baris itu.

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
propensity_nurture/
├── current.json          versi yang harus disajikan
├── v_secondary_20260831100000/    versi lama, target rollback
└── v_primary_20260902100000/
    ├── cust.npy          int64 [n_cust] — cust_no terurut
    ├── pygroup_1.npy     float32 [n_cust]
    ├── pygroup_2.npy     float32 [n_cust]
    └── meta.json         batch_id, last_update_dt, pygroup, jumlah baris
```

`meta.json` ditulis terakhir sebelum direktori di-rename, jadi keberadaannya
menandakan build selesai. API menolak direktori yang tidak punya `cust.npy`
maupun `meta.json`.

**Kenapa daftar terurut, bukan hash map.** `dict` Python untuk 50 juta
nasabah memakan beberapa GB dan tidak bisa di-mmap — tiap worker akan punya
salinannya sendiri. Array terurut bisa dibagi lewat page cache, dan
`np.searchsorted` mencari 10.000 nasabah sekaligus di level C.

**Biayanya.** Binary search butuh `log2(n_cust)` akses memori yang saling
bergantung — 26 pada 50 juta nasabah — dan CPU tidak bisa menumpuknya karena
alamat berikutnya baru diketahui setelah yang sekarang tiba. Karena itu kunci
request diurutkan dulu kalau payload-nya besar: pencarian berurutan menelusuri
simpul atas yang sama sehingga cache-nya kepakai.

**Hasilnya wajib diverifikasi.** `np.searchsorted` mengembalikan posisi
"seharusnya disisipkan", bukan tanda ketemu. Tanpa `cust[idx] == key`, nasabah
yang tidak terdaftar akan mencomot skor tetangga terdekatnya.

**Kenapa ditulis ke file, bukan langsung di RAM proses.** Supaya semua worker
uvicorn bisa mmap file yang sama secara read-only. Halaman fisiknya dipakai
bersama, jadi 4 worker memakai memori seperti 1 worker tapi punya 4 event loop
di 4 core. Ini yang memungkinkan `--workers >1` tanpa memori berlipat.

**Kenapa bukan Redis/Valkey.** Struktur numpy ~6× lebih hemat memori daripada
key-value store karena tidak ada overhead per-key, dan tidak menambah network
hop maupun komponen yang harus di-approve dan dirawat. Untuk satu instance,
cache eksternal tidak memberi apa-apa.

**Kenapa build-nya lewat file sementara.** Nomor baris tiap nasabah baru
diketahui setelah semua `cust_no` terlihat, jadi barisnya harus dibaca dua
kali. Sekali baca dari Postgres ke `_rows.bin` (16 byte per baris), lalu dua
kali baca dari file itu — lebih murah daripada dua kali scan tabel, dan
memorinya tetap terbatas berapa pun jumlah barisnya.

**Kapan dimuat ulang.** Bukan TTL. Fetcher mem-poll
`pyissue_slot_control_arg`; begitu `active_slot` atau `last_update_dt` slot
itu berubah, ia membangun versi baru lalu menulis `current.json`. API membaca file itu tiap
`watch_seconds` dan menukar pointer snapshotnya. Rollback ping-pong ikut
terbawa sendiri. Ini lebih tepat daripada TTL 24 jam yang bisa menyajikan data
basi berjam-jam kalau batch selesai lebih awal.

## Di mana filenya tersimpan di server

Tiga direktori, semuanya di sebelah `docker-compose.yml`, jadi bisa dilihat
langsung dari host tanpa masuk container:

```
/opt/propensity/            ← misalnya, tempat repo ini di-clone
├── configs/                setelan + kredensial   (read-only di container)
├── data/                   snapshot .npy          ← yang ditanya
│   └── propensity_nurture/
│       ├── current.json
│       ├── v_secondary_20260831100000/
│       └── v_primary_20260902100000/
└── logs/                   20260814_api.log, 20260814_fetcher.log
```

Di dalam container path-nya `/data/snapshots`, sesuai `snapshot_dir` di
`api_conf.yaml`; di host itu `./data`. Fetcher menulis, API me-mount `:ro`.

```bash
du -sh data/propensity_*/v_*        # ukuran tiap versi
cat data/propensity_nurture/current.json
```

Pindahkan `./data` ke disk lain kalau perlu ruang — ubah sisi kiri bind mount
di `docker-compose.yml`, `snapshot_dir` tidak perlu disentuh:

```yaml
    volumes:
      - /mnt/besar/propensity:/data/snapshots
```

Ukurannya: satu versi = `(n_cust × 8 byte)` untuk `cust.npy` + `(n_cust × 4
byte)` per pygroup. Di 50 juta nasabah dan 3 pygroup itu ~954 MB per versi,
dan `keep_per_slot: 1` menahan totalnya di dua versi (~1,9 GB) plus `_rows.bin`
sementara (2,3 GB) yang dihapus begitu build selesai.

## Serah terima fetcher → API

Dua aturan yang membuat penyerahan aman tanpa kunci di antara keduanya:

1. **Direktori versi dibangun di `.tmp` lalu di-rename.** `rename()` di dalam
   satu filesystem itu atomik, jadi versi barunya tidak pernah setengah jadi:
   keberadaannya sudah berarti seluruh `.npy` selesai ditulis. API juga
   menuntut `meta.json` ada — file terakhir yang ditulis sebelum rename.

2. **`current.json` ditulis dengan cara yang sama** (`current.json.tmp` lalu
   `os.replace`), dan API tidak pernah membuka versi yang tidak ditunjuk file
   itu.

Urutannya tidak bisa dibalik: rename direktori dulu, baru `current.json`. Jadi
saat API melihat nama versi baru, filenya sudah lengkap.

**Kenapa API tidak ikut mem-poll Postgres.** Kalau keduanya membaca tabel
kontrol, keduanya harus sepakat soal siapa yang membangun — itu yang dulu
butuh `flock` dan worker yang saling menunggu. Sekarang cuma ada satu penulis
dan `current.json` jadi satu-satunya sumber kebenaran; API bahkan tidak lagi
punya kredensial database.

**Rollback tidak membangun ulang.** Kalau versi slot sebelah masih ada di
disk, fetcher cuma menulis ulang `current.json` ke versi itu dan API pindah
dalam hitungan detik.

**Kalau fetcher gagal atau mati**, API terus menyajikan versi terakhir dari
volume — file-filenya tetap ada dan sudah ter-mmap. Restart API pun tetap
bisa, karena `current.json` masih menunjuk versi yang lengkap.

---

# BAGIAN 4 — Performa

Semua angka di bawah diukur, bukan diperkirakan.

> **Sebelum mengukur apa pun, pastikan `access_log: false`.**
> Menyalakannya memangkas throughput dari ~16.000 rps menjadi ~1.000 rps
> karena seluruh worker mengantre di satu pipe stdout. Lihat BAGIAN 0.
> `curl -s localhost:8000/status | grep access_log`

## Latency terukur (1 core, payload 10)

| Konfigurasi | Per request | Kapasitas/core |
|---|---|---|
| Awal, `BaseHTTPMiddleware` | 844 µs | 1.185 rps |
| ASGI middleware murni | 332 µs | 3.012 rps |
| + `access_log: false` | 254 µs | 3.939 rps |
| + halaman snapshot sudah panas | 148 µs | 6.757 rps |

Kalikan dengan jumlah worker. Empat worker memberi sekitar 15.000–27.000 rps.

Sebagai pembanding, kerja datanya sendiri — lookup, gather, dan serialisasi
orjson — hanya **35 µs**. Sisanya framework.

Angka ini diukur di lapisan ASGI, tanpa parsing HTTP maupun TCP. Tumpukan
penuh lewat uvicorn akan lebih tinggi, dan seberapa tinggi sangat bergantung
pada ada tidaknya `uvloop` dan `httptools`.

## Menghitung kapasitas yang dibutuhkan

```
rps yang diminta = jumlah user ÷ wait_time rata-rata
core yang perlu  = rps diminta ÷ kapasitas per core
```

Contoh 2500 concurrent user dengan jeda 0,1–0,5 detik antar request
(rata-rata 0,3), payload 10, target 100 ms:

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

**`POST /propensity` dijawab di lapisan ASGI, bukan lewat route FastAPI.**
Route-nya tetap ada — itu yang dirender `/docs` dan yang mendefinisikan
kontraknya — tapi middleware memotongnya lebih dulu. Diukur dengan memanggil
aplikasi ASGI-nya langsung tanpa socket, jadi yang tersisa murni biaya
framework:

| Payload | Lewat route FastAPI | Lewat jalur ASGI | Selisih |
|---|---|---|---|
| 10 | 119 µs | 51 µs | 68 µs (2,3×) |
| 100 | 158 µs | 82 µs | 76 µs (1,9×) |
| 1.000 | 673 µs | 411 µs | 262 µs (1,6×) |
| 10.000 | 5.120 µs | 3.948 µs | 1.172 µs (1,3×) |

Ada dua bagian di situ: ongkos tetap ~68 µs untuk routing dan dependency
solving, plus validasi pydantic yang dibayar **per `cust_no`** sehingga ikut
membesar bersama payload. Keduanya dilewati oleh `_parse_body()`, yang
menerapkan aturan yang sama persis dengan `PropensityRequest` — kalau salah
satu diubah, keduanya harus ikut.

Jangan mencoba mengukur selisih ini lewat HTTP dari satu klien Python: klien
seperti itu mentok di ~11.000 rps, dan `/health/live` yang hampir tanpa kerja
pun kena angka yang sama. Yang terukur klien, bukan server.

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

## Kecepatan build snapshot

Membangun snapshot dulu memakan 10–15 menit di 50 juta nasabah, 3 pygroup,
150 juta baris. Yang diperbaiki bukan algoritmanya, tapi berapa objek Python
yang dibuat per baris.

Diukur pada data itu persis — 50 juta nasabah, 3 pygroup, 150 juta baris,
Postgres di mesin yang sama:

| Tahap | Lama | Sekarang |
|---|---|---|
| Ambil daftar `cust_no` unik terurut | 265 s | — |
| Baca semua baris | 149 s | 30 s |
| Urutkan kunci jadi `cust.npy` | (termasuk di atas) | 14 s |
| Sebar nilai ke file pygroup | (termasuk di atas) | 12 s |
| **Total** | **432 s (7m 12s)** | **56 s** |

Di server kantor angkanya akan lebih tinggi karena databasenya lewat jaringan,
tapi perbandingannya tetap: yang dihapus adalah kerja, bukan dipindah.

Tiga perubahan:

**`COPY ... FORMAT BINARY`, bukan cursor.** Lewat cursor, asyncpg membuat satu
`Record` plus tiga objek Python per baris, lalu kode ini memanggil `int()` per
`cust_no`. Di 150 juta baris itu ratusan juta alokasi — menit-menit yang habis
sebelum satu angka pun dihitung. COPY biner mengirim baris berukuran tetap 30
byte, jadi satu blok langsung jadi array numpy lewat `np.frombuffer`. Panjang
tiap field ikut diperiksa: kalau ada `NULL`, layoutnya bergeser dan build
berhenti, bukan menghasilkan angka acak.

**`SELECT DISTINCT ... ORDER BY` dihapus** — 265 detik, lebih dari separuh
total. Itu memaksa Postgres mengurutkan 150 juta baris lalu mengirim 50 juta
baris tambahan, hanya untuk tahu daftar nasabahnya. Sekarang pengurutan
dilakukan di sisi fetcher, di memori, dari data yang memang sudah ditarik.

**Pengurutannya bukan `np.unique`** — fungsi itu menyalin dua kali lalu
quicksort. Yang dipakai `sort(kind="stable")` plus satu mask pembanding
tetangga. Timsort memanfaatkan urutan yang sudah ada, dan baris dari Postgres
memang datang berkelompok per nasabah: terukur **107 s → 14 s** di 150 juta
kunci.

Sisanya sekarang didominasi Postgres: fase baca 30 detik itu praktis sama
dengan `\copy ... TO '/dev/null'` lewat psql di mesin yang sama, jadi yang
tersisa hanyalah scan tabel dan jaringan. `copy_parallel_workers` meminta
Postgres memakai parallel seq scan untuk fase itu — terukur memangkas ~25%.

Fase build juga tidak lagi menumpuk memori: `_rows.bin` (16 byte per baris,
2,3 GB di 150 juta) dibaca ulang per blok 8 juta baris, jadi pemakaian
memorinya tetap sama entah 15 juta atau 150 juta baris.

## Biaya lookup dan kenapa kunci diurutkan dulu

Rincian satu request pada 10 juta nasabah, 4 proses jalan bersamaan (µs per
request):

| Tahap | µs |
|---|---|
| parse body | 3,9 |
| **`row_index`** | **38,9** |
| gather + round | 19,5 |
| bangun `data` | 8,8 |
| `orjson.dumps` | 2,3 |
| **total kerja data** | **73,4** |

`row_index` adalah bagian terbesarnya, dan isinya `log2(n_cust)` akses memori
berantai per nasabah — 23 pada 10 juta, 26 pada 50 juta. Selama arraynya muat
di L3 ini murah; di 1 juta nasabah `cust.npy` cuma 8 MB. Di 50 juta jadi 400
MB, jauh melewati cache, dan hampir semua akses turun ke DRAM.

Yang bisa dilakukan adalah membuat akses itu saling menolong. Kunci request
diurutkan dulu (`np.argsort`) sebelum `searchsorted`, supaya pencarian
berurutan menelusuri simpul atas yang sama dan cache-nya kepakai:

| Payload 10.000, 10 juta nasabah | `row_index` |
|---|---|
| tanpa pengurutan kunci | 17,3 ms |
| dengan pengurutan kunci | 6,7 ms |

Di bawah `_SORT_MIN` (128 kunci) pengurutannya justru lebih mahal daripada
cache miss yang dihemat, jadi dilewati.

Diukur di snapshot 50 juta nasabah, payload 10.000: **8–14 ms** per
`row_index`, tergantung seberapa panas page cache-nya. Masih jauh di bawah
target 100 ms, dan `warm_snapshot` yang menjaga ujung atas rentang itu.

Dua perbaikan yang ikut ketemu saat mengukur:

**`warm()` melangkah per halaman, bukan per 4096 elemen.** Stride lama 4096
elemen pada array int64 melompat 32 KB — menyentuh satu halaman dari tiap
delapan, sisanya tetap dingin dan baru di-fault saat request pertama datang.
Sekarang stride dihitung dari `itemsize`.

**`cust_no` yang lebih panjang dari int64 tidak lagi jadi HTTP 500.** `int()`
Python tidak punya batas, jadi `cust_no` 30 digit lolos parsing lalu meledak
sebagai `OverflowError` di dalam `np.asarray(..., int64)`. Sekarang dianggap
tidak ketemu, sama seperti `cust_no` asing lainnya.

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

Runtut dari belakang — fetcher dulu, baru API.

```bash
docker compose exec fetcher python fetcher.py --check   # versi yang dipublikasikan
docker compose logs --tail 50 fetcher                   # "built ...", "now serving ..."
curl -s localhost:8000/status | python -m json.tool
```

- fetcher `--check` masih versi lama → build belum selesai atau `cycle failed`
  di lognya; API memang belum boleh pindah
- fetcher sudah versi baru tapi `/status` belum → tunggu `watch_seconds`, lalu
  picu `POST /admin/refresh`
- `snapshot.version` di `/status` beda-beda antar panggilan → normal, tiap
  panggilan mendarat di worker acak dan yang tertinggal akan menyusul di
  interval berikutnya
- `last_error` terisi → pemuatan gagal, snapshot lama dipertahankan
- `mapped_mb` jauh di atas RAM container → normal; itu ukuran yang dipetakan,
  bukan yang residen. Halaman baru dimuat saat disentuh

## Disk penuh oleh versi lama

`keep_per_slot` menahan jumlah versi per slot, dan pemangkasan jalan tiap kali
fetcher mempublikasikan versi baru. Kalau tidak ada batch baru berhari-hari,
tidak ada yang dipangkas — jumlahnya memang sudah di batas.

Direktori berakhiran `.tmp` adalah build yang gagal di tengah; fetcher
menghapusnya saat siklus berikutnya, dan menghapusnya manual juga aman.

## pygroup_ref_arg dikelola di luar pipeline

Loader tidak membuat maupun mengisi `pygroup_ref_arg`. Isinya sudah ada di
database, dan loader hanya membacanya: tiap kolom propensity di DataFrame
harus punya baris dengan `pygroup_name` yang sama persis untuk pyissue itu.

Kalau ada yang belum terdaftar, loader berhenti sebelum menulis apa pun:

```
pygroup not registered in daropis_schema.pygroup_ref_arg for pyissue
'nurture': AutomotiveLoanKPR. Register it there first, or rename the column
to match an existing pygroup_name.
```

Efek sampingnya bagus: karena tidak ada lagi `pygroup_id` yang dihitung di
sisi Python, memuat beberapa pyissue **bersamaan** tidak lagi berisiko rebutan
nomor.

Fetcher membaca tabel yang sama untuk tahu file pygroup apa yang harus dibuat.
Kalau `pygroup_id` di view tidak satu pun cocok dengan yang terdaftar, build
gagal dengan pesan itu — bukan menghasilkan snapshot berisi `null` semua.

## Verifikasi setelah load

```sql
-- slot mana yang aktif, dan kapan tiap slot terakhir dimuat
SELECT c.pyissue, c.active_slot, c.status,
       p.last_update_dt AS primary_dt, s.last_update_dt AS secondary_dt
FROM   daropis_schema.pyissue_slot_control_arg c
LEFT   JOIN daropis_schema.pyissue_batch_metadata_arg p
       ON p.metadata_id = c.primary_metadata_id
LEFT   JOIN daropis_schema.pyissue_batch_metadata_arg s
       ON s.metadata_id = c.secondary_metadata_id;

-- view menunjuk ke tabel mana
SELECT pg_get_viewdef('daropis_schema.pyissue_nurture_arg'::regclass, true);
```

Query pertama menggantikan pemeriksaan lama `GROUP BY metadata_id`: sejak
`metadata_id` tetap per slot, yang menandai "data ini versi kapan" adalah
`last_update_dt`, bukan lagi id yang bertambah.

