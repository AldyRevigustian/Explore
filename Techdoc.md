# Pyla Docs

**Dokumentasi Pyla.**

| | |
|---|---|
| **Nama library** | Pyla (bagian dari package utility `lisa` / `mira`) |
| **Import LISA  (production)** | `from lisa.utility import pyla` |
| **Import MIRA (development)** | `from mira.utility import pyla` |
| **Paket produksi (pip)** | `dpa-lisa==4.0.0` (registry internal) |
| **Versi terakhir** | 0.1.40 (7 Desember 2026) |
| **Entry Point** | `session = pyla.ImpylaSession()` |

---

## Daftar Isi

1. [Ringkasan](#1-ringkasan)
2. [MIRA vs LISA](#2-mira-vs-lisa)
3. [Struktur Proyek](#3-struktur-proyek)
4. [Arsitektur Overview](#4-arsitektur-overview)
5. [Penjelasan Per File](#5-penjelasan-per-file)
6. [Flow Utama](#6-flow-utama)
7. [Setup & Cara Develop](#7-setup--cara-develop)
8. [Referensi Type Mapping](#8-referensi-type-mapping)
9. [Pitfalls untuk Developer](#9-pitfalls-untuk-developer)
10. [Glosarium](#10-glosarium)

---

## 1. Ringkasan

**Pyla** adalah library *low-code data management* untuk **Impala di Cloudera Machine Learning (CML)**. Pyla menjembatani **pandas/polars** dengan **Impala**, lewat HDFS dan HiveServer2/Thrift.

Dengan Pyla, user tidak perlu lagi mengurus sendiri CTAS manual, upload Parquet ke HDFS, `REFRESH` / `INVALIDATE METADATA`, partition migration, maupun schema drift.

**Kemampuan inti**

| Kategori | API | Fungsi |
|---|---|---|
| **Write** | `session.write(df, table, mode=...)` | Tulis DataFrame pandas/polars ke tabel Impala lewat HDFS Parquet. Mode: `create`, `append`, `overwrite`. |
| **Upsert** | `session.upsert(df, table, key_columns=[...])` | Update-or-insert berdasarkan key columns. |
| **Delete** | `session.delete(table, partition=...)` atau `where_sql=...` | Drop partition, atau hapus baris lewat CTAS rewrite. |
| **Bulk Insert** | `session.bulk_insert(...).from_parquet(dir)` | Muat banyak file Parquet besar lewat pipeline producer-consumer. |
| **Query** | `session.sql(query)` | Menghasilkan `ImpylaDataFrame` (lazy). Lanjutkan dengan `.to_pandas()`, `.to_polars()`, `.to_parquet()`, `.write()` atau `.exec()`. |
| **Inspect** | `session.inspect(table)` | `info()`, `count()`, `columns()`, `head/tail/sample()`, `describe()`, `duplicate_check()`. |
| **Utility** | `load_parquet(path)` | Baca folder Parquet (`.parq`/`.parquet`) menjadi pandas DataFrame, dengan ukuran batch otomatis. |

**Fitur otomatis yang menjadi pembeda**

| Fitur | Yang dilakukan |
|---|---|
| **Auto schema-drift** | Saat `append`, kolom baru di DataFrame otomatis ditambahkan ke tabel (`ALTER TABLE ADD COLUMNS` atau partition migration). Bisa dimatikan dengan `auto_alter=False`. |
| **Auto ACID → non-ACID** | Tabel transactional terdeteksi saat write/upsert, lalu otomatis dikonversi. |
| **Auto DECIMAL(p,s)** | Presisi dan skala dideteksi dari nilai `Decimal` Python saat membuat tabel baru. |
| **Auto timestamp partition encoding** | Nilai partition bertipe timestamp di-encode (`:` → `%3A`) agar aman di path HDFS, lalu di-decode otomatis saat export. |
| **Memory-aware batching** | Ukuran batch/chunk dihitung dari RAM container yang tersedia (cgroup-aware). |

---

## 2. MIRA vs LISA

Bab ini paling penting untuk dipahami developer. Isinya menjawab dua pertanyaan:

1. Kenapa Pyla **tidak bisa dirilis sendiri**?
2. Kenapa kode yang sama punya **dua nama package**?

### 2.1 Dua channel, satu kode

| | **mira** | **lisa** |
|---|---|---|
| **Peran** | Channel **development** | Channel **production** |
| **Import user** | `from mira.utility import pyla` | `from lisa.utility import pyla` |
| **Cara distribusi** | **Zip manual** dari maintainer, misalnya `lisa-pyla-dev.zip` di root repo, di-build dengan `build.sh` | Rilis resmi **bersama library tim bernama `lisa`** |
| **Siapa yang pakai** | User yang butuh fitur Pyla **terbaru** sebelum rilis `lisa` berikutnya | User production dan lingkungan yang stabil |
| **Deploy** | Tidak pernah di-deploy ke production; hanya artifact zip | Di-deploy bersama pipeline rilis tim `lisa` |
| **Install oleh user** | Zip manual (bukan pip) | `pip install dpa-lisa==4.0.0` |

> **Catatan nama paket:** di registry internal, paketnya bernama **`dpa-lisa`** (versi saat ini **4.0.0**). Setelah di-install, modulnya tetap diimpor sebagai `lisa.utility.pyla`. Lihat [7.6](#76-build--rilis).

### 2.2 Kenapa ada dua channel?

Pyla **menempel di library tim bernama `lisa`**. Maintainer Pyla tidak bisa men-deploy perubahan ke production kapan saja, karena **harus menunggu jadwal deploy `lisa`**. Akibatnya:

1. Perubahan Pyla yang sudah selesai di-test **menunggu** rilis `lisa` berikutnya.
2. Selama masa tunggu, user yang mendesak butuh versi terbaru diberi **build `mira`** (zip, install manual) sebagai jalan tengah.

> **Ringkasnya:** `mira` = versi terbaru yang sudah jadi tapi belum masuk production. `lisa` = versi production yang dirilis resmi bersama tim.

### 2.3 Dampak bagi developer

- **Kode sumbernya identik.** Yang berbeda hanya nama root package: `mira/` atau `lisa/`.
- Struktur di bawahnya sama: `utility/pyla/...`.
- Di repo ini root package bernama **`lisa`** (`lisa/utility/pyla/`). Build untuk channel mira memakai root **`mira`** (`mira/utility/pyla/`).

Saat menyiapkan zip mira:

1. Rename folder root package menjadi `mira`.
2. Pastikan semua import internal tetap relatif (`from .session import ...`).

Dengan begitu tidak ada kode yang perlu diubah selain nama folder root.

---

## 3. Struktur Proyek

Gambaran isi repo. Bab 5 menjelaskan setiap file secara rinci.

```
lisa-pyla-dev/
├── lisa/                          # root package (channel production)
│   ├── __init__.py                # KOSONG (hanya penanda package)
│   └── utility/
│       └── pyla/                  # ===== LIBRARY INTI =====
│           ├── __init__.py        # export publik: ImpylaSession, load_parquet, version
│           ├── configs.py         # baca config koneksi Impala dari env var
│           ├── connection.py      # ConnectionManager + retry/reconnect + cursor wrapper
│           ├── session.py         # ImpylaSession - facade utama (entry point user)
│           ├── README.md          # dokumentasi user
│           ├── batch/
│           │   └── batch_inserter.py   # pipeline producer-consumer bulk insert
│           ├── core/
│           │   ├── table_manager.py    # Core library (write/upsert/delete/CTAS)
│           │   ├── dataframe.py        # ImpylaDataFrame + lazy result (to_pandas/to_polars)
│           │   ├── data_exporter.py    # Export query → pandas/polars/parquet
│           │   └── table_inspector.py  # Inspect/profiling tabel
│           └── utils/
│               ├── query_builder.py    # Semua SQL builder + mapping dtype → Impala
│               ├── progress.py         # Display progres (step-by-step, banner, summary)
│               ├── memory.py           # Memory advisor (cgroup-aware RAM)
│               ├── parquet.py          # Helper baca/tulis Parquet + batch sizing
│               ├── type_mappings.py    # Mapping Impala type → pandas/polars dtype
│               ├── dataframe_option.py # ImpylaPandasFrame (subclass pandas utk display opts)
│               ├── load_parquet.py     # Utility load_parquet()
│               ├── query_type.py       # Deteksi SELECT vs direct query
│               └── hdfs.py             # resolve_hdfs_path() (namespace dinamis)
├── tests/                         # 17 file unit test (unittest + mock, tanpa cluster)
├── pyproject.toml                 # metadata package "lisa" v0.1.40 + dependencies
├── build.sh                       # build zip distribusi (mira channel)
└── changelog.md                   # riwayat versi 0.1.1 → 0.1.40
```

---

## 4. Arsitektur Overview

### 4.1 Layering

```dot
digraph {
    rankdir=TB; splines=ortho; nodesep=0.6; ranksep=0.8;
    fontname="DejaVu Sans"; fontsize=9;
    node [fontname="DejaVu Sans", fontsize=9, style=filled, fillcolor="#fafafa", shape=box, margin="0.15,0.08"];
    edge [color="#888", arrowsize=0.7];

    subgraph cluster_User {
        label="User"; style=filled; fillcolor="#eef6ff"; fontsize=8;
        U [label="pyla.ImpylaSession()", fillcolor="#d6eaff"];
    }
    subgraph cluster_Facade {
        label="Facade"; style=filled; fillcolor="#eeffee"; fontsize=8;
        S [label="ImpylaSession", fillcolor="#d6ffd6"];
    }
    subgraph cluster_Core {
        label="Core"; style=filled; fillcolor="#fff8ee"; fontsize=8;
        TM [label="TableManager", fillcolor="#ffe8cc"];
        DF [label="ImpylaDataFrame", fillcolor="#ffe8cc"];
        DE [label="DataExporter", fillcolor="#ffe8cc"];
        TI [label="TableInspector", fillcolor="#ffe8cc"];
        BI [label="BatchInserter", fillcolor="#ffe8cc"];
    }
    subgraph cluster_Utils {
        label="Utils"; style=filled; fillcolor="#f8eeff"; fontsize=8;
        QB [label="SQL Builder", fillcolor="#f0d6ff"];
        PR [label="Progress", fillcolor="#f0d6ff"];
        MEM [label="Memory Advisor", fillcolor="#f0d6ff"];
        PQ [label="Parquet Helper", fillcolor="#f0d6ff"];
        TYM [label="Type Mappings", fillcolor="#f0d6ff"];
        HDFS [label="HDFS Helper", fillcolor="#f0d6ff"];
    }
    subgraph cluster_Infra {
        label="Infra"; style=filled; fillcolor="#ffeeee"; fontsize=8;
        CM [label="ConnectionManager", fillcolor="#ffd6d6"];
        CFG [label="Configs", fillcolor="#ffd6d6"];
    }
    subgraph cluster_External {
        label="External"; style=filled; fillcolor="#f0f0f0"; fontsize=8;
        IMP [label="Impala", fillcolor="#ddd", shape=ellipse];
        H [label="HDFS", fillcolor="#ddd", shape=ellipse];
    }

    U -> S [style=bold];
    S -> TM; S -> DF; S -> BI; S -> TI; S -> CM;
    DF -> DE; DF -> TM;
    BI -> S; BI -> TM;
    TM -> QB; TM -> PR; TM -> HDFS; TM -> CM; TM -> H;
    DE -> QB; DE -> PR; DE -> CM; DE -> H;
    TI -> QB;
    CM -> CFG;
    CM -> IMP;
}
```

Prinsip utama arsitekturnya:

- **`ImpylaSession` adalah satu-satunya pintu masuk user.** Semua operasi lewat sana.
- **`ConnectionManager` dipakai bersama** oleh semua manager dalam satu session, dengan satu koneksi TCP/Thrift ke Impala.
- **`TableManager` adalah otak write-path.** Modul ini paling besar dan paling sering berubah.
- **Semua SQL dirakit di `query_builder.py`** sebagai pure function, sehingga mudah di-unit test. Manager tinggal mengeksekusi.
- **Semua operasi HDFS memakai CLI `hdfs dfs` lewat subprocess**, bukan library HDFS client. Akibatnya binary `hdfs` harus ada di PATH dan Kerberos ticket harus aktif (lihat [7.1](#71-requirements-runtime)).
- **Tampilan dipisah dari logika.** `utils/progress.py` mengurus semua tampilan. Setiap manager menerima objek progress, atau `_NoOpProgress` saat `show_progress=False`.

### 4.2 Keputusan desain

| Keputusan | Alasan |
|---|---|
| Write lewat **HDFS Parquet + `hdfs dfs -put`**, bukan `INSERT` per baris | Impala lambat untuk insert kecil-kecil. Parquet + put sekaligus jauh lebih cepat, dan Parquet adalah format native Impala. |
| **CTAS** untuk query → tabel (`write_from_query`) | Data tidak pernah keluar dari Impala, jauh lebih cepat daripada streaming `fetchmany`. |
| **Staging table + rename** untuk upsert/delete | Memberi perilaku "atomic" dari sisi user, karena Impala tidak punya UPDATE/DELETE per baris yang efisien. |
| **Schema cache** di `TableManager._schema_cache` | Menghilangkan `DESCRIBE` berulang di dalam loop write/upsert. |
| **Retry + idle-reconnect** di `ConnectionManager` | Koneksi Thrift ke Impala sering putus saat idle. Idle lebih dari 60 detik memicu reconnect. |
| **Redam log thrift/impala + stderr** (`_quiet_transport`) | Library impala/thrift sangat ramai log. User biasa tidak butuh stacktrace thrift. |
| **File Parquet dipecah ~256 MB**, diukur dari sampel 500 baris pertama | Menghindari terlalu banyak file kecil (overhead metadata) sekaligus file raksasa. |
| **Shadow column `__pyla_`** saat export tabel partitioned | Kolom partition tetap tertulis di file Parquet dan struktur folder tetap terbentuk, jadi tidak perlu post-processing setelah download. |
| **Timestamp partition di-encode `%3A`** | Karakter `:` bermasalah di path HDFS dan partition spec. Encoding URL-safe, lalu di-decode otomatis saat export. |

---

## 5. Penjelasan Per File

> Setiap file dijelaskan dengan pola yang sama: **tujuannya**, **isi utama** (kelas/fungsi), lalu **catatan implementasi**.

### 5.1 `lisa/__init__.py`

File kosong, hanya penanda package `lisa`. Semua kode ada di `lisa/utility/pyla/`.

### 5.2 `lisa/utility/pyla/__init__.py`

```python
from .session import ImpylaSession
from .utils.load_parquet import load_parquet
version = "0.1.40"
__all__ = ["ImpylaSession", "load_parquet", "version"]
```

API publik library hanya tiga: `ImpylaSession`, `load_parquet` dan `version`.

> ⚠️ `version` di file ini harus **disamakan manual** dengan `pyproject.toml`. Lihat [7.7](#77-checklist-bump-versi-jangan-sampai-ada-yang-kelewat).

### 5.3 `configs.py`

Berisi satu fungsi: `get_impala_config()`.

- Membaca env var **`PYLA_IMPALA_HOSTNAME`** dengan format `"host:port"`, dipecah dengan `rsplit(":", 1)`.
- Jika env var belum diset, fungsi melempar `ValueError`.

Sejak **v0.1.39**, `IMPALA_DEV_CONFIG` dan `IMPALA_PROD_CONFIG` sudah dihapus; semua konfigurasi lewat env var di atas. Parameter `env` di `ImpylaSession` dan `ConnectionManager` sudah deprecated: masih diterima demi kompatibilitas, tetapi memunculkan `DeprecationWarning`.

### 5.4 `connection.py`

Mengelola **siklus hidup koneksi ke Impala**.

| Komponen | Fungsi |
|---|---|
| `_quiet_transport()` | Meredam log thrift/impala yang ramai dan menahan stderr. |
| `ImpylaConnectionError` | Exception standar saat koneksi tetap gagal setelah retry habis. |
| `_RetryingCursor` | Cursor yang otomatis reconnect **sekali** saat koneksi putus. |
| `ConnectionManager` | Kelas utama (lihat di bawah). |

Perilaku `ConnectionManager`:

- Koneksi dibuat **eager**, langsung di konstruktor.
- Idle lebih dari 60 detik memicu reconnect otomatis.
- Akses cursor diserialisasi antar thread dengan `threading.Lock`.

### 5.5 `session.py`

**Facade utama.** Semua method yang dipanggil user bermula di sini.

| Method | Delegasi ke | Catatan |
|---|---|---|
| `__init__` | `ConnectionManager` + `TableManager` | Koneksi dibuat **eager** di konstruktor. |
| `refresh` | `TableManager.refresh` | `REFRESH` manual. |
| `sql` → `ImpylaDataFrame` | `ConnectionManager.get_cursor()` | Lazy; query belum dijalankan. |
| `inspect` → `TableInspector` | langsung | |
| `write` | `TableManager.write` | `data` boleh pandas, polars, atau `ImpylaDataFrame`. |
| `upsert` | `TableManager.upsert` | `ImpylaDataFrame` dan polars dikonversi dulu ke pandas. |
| `delete` | `TableManager.delete` | Isi `partition` **atau** `where_sql`, tidak boleh keduanya. |
| `bulk_insert` → `BatchInserter` | `BatchInserter` | Mendukung method chaining. |
| `close` | `ConnectionManager.close` | |
| `__enter__` / `__exit__` | | Mendukung blok `with`. |

> ⚠️ `_transport_error_ctx()` menelan `TTransportException` secara default (`True`). Akibatnya error transport bisa hilang diam-diam. Untuk melihatnya, buat session dengan `suppress_transport_warn=False`.

### 5.6 `core/table_manager.py`

**Core library.** Semua operasi tulis (write, upsert, delete, CTAS) ada di sini. Isinya dibagi per urusan, dijelaskan satu per satu di bawah.

#### 5.6.1 Konstanta & tabel mapping

| Konstanta | Isi | Fungsi |
|---|---|---|
| `_MAX_PARQUET_FILE_SIZE` | 256 MB | Target ukuran tiap file Parquet. |
| `_VALID_MODES` | `{"create", "append", "overwrite"}` | Mode write yang sah. |
| `_WRITE_STEP_COUNTS` | `{"create": 3, "append": 3, "overwrite": 4}` | Jumlah step progress default. Untuk `append` bisa bertambah. |
| `_DECIMAL_RE` | regex | Mengenali string tipe `DECIMAL(p,s)`. |
| `_DT_LIKE_STR_RE` | regex | Mengenali string berpola `YYYY-MM-DD HH:MM:SS`, untuk coercion partition timestamp. |

Ada juga tiga dict konversi ke `pyarrow.DataType`: `IMPALA_TO_PA`, `PANDAS_TO_PA` dan `POLARS_TO_PA`. `PANDAS_TO_PA` mencakup:

- nullable dtype (`Int8` sampai `UInt64`),
- semua resolusi `datetime64[s/ms/us/ns]`,
- `date32[day][pyarrow]`.

#### 5.6.2 Schema cache

Schema tabel disimpan di cache agar tidak perlu `DESCRIBE` berulang kali.

- **Bentuk:** `_schema_cache = {table_name: (data_cols, part_cols)}`. Tiap bagian berupa dict `{nama_kolom: IMPALA_TYPE}`.
- **Akses:** `_cache_schema()`, `_get_cached_schema()`, `_invalidate_cache()`.

Cache **dikosongkan otomatis** setiap ada DDL yang mengubah schema:

- `_drop_table()`
- `_apply_alter_data_cols()` dan `_apply_alter_part_cols()`
- rename setelah upsert non-partitioned
- CTAS `append` ke tabel yang sudah ada

Saat cache kosong, `_get_table_schema(cursor, table_name)` mengisinya dengan langkah:

1. `SHOW PARTITIONS` untuk mengetahui kolom partition (kolom sebelum marker `#Rows`).
2. `DESCRIBE` untuk semua kolom.
3. Memisahkan `data_cols` dan `part_cols`.
4. Menyimpan hasilnya ke cache.

#### 5.6.3 Public: `write()`

`write()` menulis DataFrame ke tabel. Detail alurnya ada di [6.2](#62-sessionwrite---dataframe--tabel-impala).

| # | Fungsi | Tugas |
|---|---|---|
| 1 | `_validate_inputs()` | Pastikan df tidak kosong, tipenya benar, mode valid, dan kolom partition ada di df. |
| 2 | `_coerce_timestamp_partition_cols()` | Ubah kolom partition bertipe timestamp menjadi string ter-encode `%3A`. Ada varian pandas dan polars. |
| 3 | `_pre_scan_append()` | Khusus `append`: hitung perbedaan schema **sebelum** progress dimulai, supaya jumlah step akurat. |
| 4 | `ProgressManager` | Buat objek progress (atau `_NoOpProgress`). |
| 5 | dispatch | Panggil `_handle_create`, `_handle_append` atau `_handle_overwrite`. |
| 6 | selesai | Sukses → `progress.complete_operation(total_files)`. Gagal → `fail_operation`, lalu exception dilempar ulang. |

#### 5.6.4 Public: `write_from_query()` - jalur CTAS

`write_from_query()` menulis **hasil query** langsung ke tabel tujuan. Fungsi ini dipanggil oleh `ImpylaDataFrame.write()`. Karena memakai CTAS, data tidak pernah keluar dari Impala.

**Pemeriksaan awal**

1. Validasi `mode`.
2. Cek apakah tabel tujuan sudah ada (`target_exists`). Untuk `append`, cek juga apakah tabelnya ACID (`is_acid`).
3. Jika `partition_by` diisi, hitung NULL di kolom partition dengan `SELECT SUM(CASE WHEN col IS NULL ...)`. Ada NULL → `ValueError`, karena kolom partition tidak boleh NULL.

**Pemilihan handler**

| Mode | Tabel tujuan | Handler | Yang terjadi |
|---|---|---|---|
| `create` | belum ada | `_handle_ctas_create` | CTAS langsung. |
| `overwrite` | ada / belum | `_handle_ctas_overwrite` | CTAS langsung, dengan guard self-reference. |
| `append` | belum ada | `_handle_ctas_append_new` | CTAS langsung. |
| `append` | sudah ada | `_handle_ctas_append_existing` | CTAS ke tabel temp, lalu file-nya disalin ke tabel tujuan. |

> ⚠️ **Guard self-reference pada `overwrite`.** Nama tabel tujuan tidak boleh muncul di dalam query. Pyla mengeceknya dengan regex setelah backtick dan tanda kutip dibuang. Alasannya: CTAS overwrite yang sekaligus membaca tabel yang sama tidak aman.

**Langkah `append` ke tabel yang sudah ada**

1. Jika tabel tujuan ACID, konversi dulu ke non-ACID.
2. CTAS ke tabel temp `__ctas_temp_{tbl}_{timestamp}` dengan `match_target_order=True`. Urutan dan tipe kolom dipaksa mengikuti tabel tujuan; kolom yang tidak ada diisi `CAST(NULL AS type)`.
3. Salin file HDFS dari tabel temp ke lokasi tabel tujuan:
   - tabel biasa: `_hdfs_cp_files` (flat),
   - tabel partitioned: `_hdfs_cp_with_structure`, lalu `RECOVER PARTITIONS`.
4. Drop tabel temp.

**Inferensi schema (saat tabel tujuan belum ada)**

`_infer_schema_from_query()` menentukan tipe tiap kolom:

1. Probe `LIMIT 0` untuk mendapatkan nama kolom.
2. `_extract_source_tables()` mencari tabel sumber dengan regex `FROM|JOIN db.table`.
3. `_build_merged_schema()` mengambil tipe kolom dari tabel-tabel sumber itu.

Kolom alias atau kolom hasil hitungan yang tidak ditemukan di tabel sumber mendapat tipe `None`, artinya tidak di-CAST.

**Helper CTAS**

`_ctas()` dan `_ctas_with_partition()` selalu bekerja dengan urutan yang sama: set opsi UTF-8, probe `LIMIT 0`, lalu menyusun CTAS:

```sql
SET parquet_annotate_strings_utf8=true;
CREATE TABLE ... STORED AS PARQUET
TBLPROPERTIES ('transactional'='false')
AS SELECT ...
```

- Dengan `match_target_order=True`, kolom di-CAST sesuai `target_schema` dan kolom yang hilang diisi NULL.
- Kolom partition selalu diletakkan paling akhir di klausa SELECT.

#### 5.6.5 Handler write: `_handle_create` / `_handle_append` / `_handle_overwrite`

| Handler | Step | Alur |
|---|---|---|
| `_handle_create` | 3 | Cek tabel → `_create_table()` (DDL dari `build_create_table_sql`) → `_write_parquet_to_hdfs()`. |
| `_handle_append` | 3–4+ (dinamis) | Lihat langkah di bawah. |
| `_handle_overwrite` | 4 | Cek tabel → drop (kalau ada) → create → write. |

- **`_handle_create`:** tabel harus belum ada. Kalau sudah ada → `RuntimeError` yang menyarankan `append` atau `overwrite`.
- **`_handle_overwrite`:** schema **selalu dibangun ulang dari DataFrame**. Tidak ada `auto_alter` di sini.

**Langkah `_handle_append`**

1. Ambil hasil `pre_scan` dari `_pre_scan_append`. Kalau `None`, cek keberadaan tabel secara langsung.
2. Jika tabel yang ada partitioned, user **wajib** memberi `partition_by` yang **sama persis** (tidak peka huruf besar/kecil). Kalau tidak → `ValueError`.
3. Tabel belum ada → buat otomatis, lalu write (3 step).
4. Tabel sudah ada → terapkan perbedaan schema (skenario di [6.3](#63-schema-diff-saat-append-3-skenario)):

| Perbedaan schema | Tindakan |
|---|---|
| tidak ada | hanya step "Schema check" |
| hanya kolom data baru | `_apply_alter_data_cols` |
| hanya kolom partition baru | `_apply_alter_part_cols` (partition migration) |
| keduanya | dua step di atas |

5. Tabel ACID → tambah step konversi `_convert_acid_to_nonacid`.
6. Terakhir: write Parquet, lalu `_invalidate_cache`.

#### 5.6.6 Auto-alter: `_apply_alter_data_cols` & `_apply_alter_part_cols`

**Kolom data baru**

1. `ALTER TABLE ... ADD COLUMNS (...)`.
2. `INVALIDATE METADATA`, lalu kosongkan cache.

Baris lama otomatis bernilai NULL di kolom baru.

**Kolom partition baru (partition migration)**

Impala **tidak bisa** meng-`ALTER` kolom partition secara langsung. Karena itu Pyla memindahkan tabel:

1. `build_partition_migration_ctas_sql` → CTAS ke tabel `__migrate_{tbl}_{ts}` dengan schema partition baru. Baris lama mendapat `CAST(NULL AS tipe)` di kolom partition baru.
2. Drop tabel asli.
3. Rename tabel migrasi ke nama asli.
4. `INVALIDATE METADATA`, lalu kosongkan cache.

> ⚠️ **Kalau gagal di tengah jalan**, tabel migrasi dihapus dengan `_safe_drop` dan error dilempar ulang. Sebelum langkah 2, tabel asli masih utuh. Error `Memory limit exceeded` (OOM) mendapat pesan khusus yang menyarankan export dulu.

#### 5.6.7 Konversi ACID: `_is_acid_table` & `_convert_acid_to_nonacid`

- **`_is_acid_table()`** membaca `DESCRIBE FORMATTED` dan mencari baris `transactional = true`.
- **`_convert_acid_to_nonacid()`** menjalankan:
  1. CTAS ke `__migrate_...` dengan `TBLPROPERTIES ('transactional'='false')`. Kolom non-partition ditulis dulu, kolom partition terakhir.
  2. Drop tabel asli.
  3. Rename tabel migrasi ke nama asli.
  4. Kosongkan cache dan metadata.

> ⚠️ **Jika drop berhasil tetapi langkah berikutnya gagal**, Pyla melempar `RuntimeError` berisi instruksi pemulihan manual: `ALTER TABLE <migrate> RENAME TO <asli>`. Data tidak hilang.

#### 5.6.8 Public: `upsert()`

**Persiapan**

1. Validasi input dengan `_validate_inputs` dan `_validate_key_columns`. Key columns tidak boleh kosong dan harus ada di df.
2. Coerce kolom partition bertipe timestamp.
3. **Pre-scan schema.** Cache hit → tanpa query SQL. Cache miss → satu cursor untuk cek keberadaan tabel sekaligus mengambil schema.
4. `_check_schema_compatibility()` memeriksa skenario A/B/C ([6.3](#63-schema-diff-saat-append-3-skenario)). Jika `auto_alter=False` dan ada kolom baru → `ValueError`.

**Jumlah step progress**

| Kondisi tabel | Jumlah step |
|---|---|
| tabel baru | 3 |
| partitioned | 3 + step alter |
| non-partitioned | 5 + step alter |

**Eksekusi**

Jika tabel belum ada, Pyla memakai `_handle_upsert_fallback_create`, yaitu create biasa. Jika tabel sudah ada, `_run_upsert()` memilih jalur berikut.

*Tabel non-partitioned: tulis ulang penuh lewat LEFT JOIN CTAS*

1. (Opsional) ALTER atau migrasi schema.
2. Tulis data masuk ke **staging table** `__staging_{tbl}_{ts}` (non-partitioned).
3. `build_left_join_merge_sql` → CTAS ke `__new_{tbl}_{ts}`, berisi baris target yang key-nya **tidak** ada di staging, `UNION ALL` seluruh isi staging. Dipilih LEFT JOIN + hash join karena lebih cepat di Impala daripada `NOT IN`.
4. Drop tabel lama → rename `__new_...` ke nama asli → `INVALIDATE METADATA` → kosongkan cache.
5. Blok `finally`: staging table **selalu** dihapus, sukses maupun gagal.
6. Jika gagal: `_safe_drop(new_table)`, lalu `RuntimeError` yang menyebut step terakhir.

*Tabel partitioned: `INSERT OVERWRITE` hanya untuk partisi yang terdampak*

1. (Opsional) ALTER atau migrasi schema.
2. Tulis data masuk ke staging (non-partitioned).
3. `SELECT DISTINCT <kolom partition> FROM staging` untuk mendapat daftar partisi yang terdampak.
4. Untuk setiap partisi: `build_insert_overwrite_sql` → `INSERT OVERWRITE target PARTITION (...) SELECT ... UNION ALL ...`.
5. Blok `finally`: hapus staging.

> **Partisi yang tidak tersentuh data baru tidak dibaca maupun ditulis sama sekali.**

#### 5.6.9 Public: `delete()`

**Validasi**

- Isi **salah satu**: `partition` atau `where_sql`. Kosong keduanya atau terisi keduanya → `ValueError`.
- Tabel harus ada. Kalau tidak → `RuntimeError`.

**Jalur yang dipakai**

| Argumen | Tabel partitioned | Tabel non-partitioned |
|---|---|---|
| `partition=` | `_handle_delete_partition` | `ValueError` (gunakan `where_sql`) |
| `where_sql=` | `NotImplementedError` (gunakan `partition=`) | `_handle_delete_ctas` |

**`_handle_delete_partition`**

1. Validasi nama kolom partition.
2. Partition **non-boolean**: `build_drop_partition_sql` untuk setiap partisi → `INVALIDATE METADATA` → (opsional) `REFRESH`.
3. Partition **BOOLEAN** memakai jalur khusus, karena Impala bermasalah men-drop partisi boolean lewat SQL saja:
   1. Susun path HDFS secara manual (`_build_partition_hdfs_path`).
   2. Hapus foldernya: `hdfs dfs -rm -r -skipTrash` (`_hdfs_rm_partition`).
   3. `INVALIDATE METADATA`.
   4. Baru jalankan `DROP IF EXISTS PARTITION`.

**`_handle_delete_ctas`**

Impala tidak punya DELETE per baris yang efisien, jadi tabel ditulis ulang penuh:

1. CTAS `__delete_{tbl}_{ts}` = `SELECT ... FROM asli WHERE NOT (where_sql)`.
2. Drop tabel asli.
3. Rename `__delete_...` ke nama asli, lalu kosongkan cache dan metadata.

> ⚠️ Jika gagal **setelah drop**, Pyla melempar `RuntimeError` berisi instruksi pemulihan (`ALTER TABLE __delete_... RENAME TO ...`). Error OOM mendapat pesan khusus: tabel terlalu lebar untuk ditulis ulang penuh, gunakan delete per partisi.

#### 5.6.10 Write Parquet ke HDFS

Fungsi utamanya `_write_parquet_to_hdfs(cursor, df, table_name, refresh, partition_by)`:

- df kosong → return 0.
- Lokasi tabel diambil dari `DESCRIBE FORMATTED`, lalu `resolve_hdfs_path()`.
- Pekerjaan diteruskan ke salah satu dari 4 varian penulis:

| Varian | Input | Partitioned |
|---|---|---|
| `_write_subprocess` | pandas | tidak |
| `_write_subprocess_pl` | polars | tidak |
| `_write_subprocess_partitioned` | pandas | ya |
| `_write_subprocess_partitioned_pl` | polars | ya |

**Algoritma inti (non-partitioned)**

1. **Susun schema Arrow.** Ambil `data_cols` tabel (cache-aware), lalu `_build_pyarrow_schema(df, data_cols)`.
   - Tipe di **schema tabel menang**.
   - Pengecualian: tipe tabel `STRING` tetapi dtype di df bukan string → pakai tipe hasil inferensi.
   - Kolom baru di df ditambahkan di akhir dengan tipe hasil inferensi.
2. **Samakan urutan kolom:** `df.reindex(columns=ordered_cols)`.
3. **Konversi ke Arrow:** `pa.Table.from_pandas(df, schema=pa_schema, preserve_index=False)`. Untuk polars: `df.to_arrow().cast(pa_schema)`.
4. **Estimasi jumlah file.** Tulis 500 baris pertama ke buffer untuk mengukur `bytes_per_row`, lalu:
   - `rows_per_file = 256MB / bytes_per_row`
   - `n_files = ceil(total_rows / rows_per_file)`
5. **Tulis file lokal** ke `tempfile.mkdtemp(prefix="pyla_stage_...")` dengan nama `pyla_{ts}_{i:04d}.parquet` (Parquet v1.0, kompresi **snappy**).
6. **Upload sekaligus** dengan **satu perintah** `hdfs dfs -put -f <semua file> <location>`, bukan per file.
7. Blok `finally`: `shutil.rmtree(stage_dir)`.
8. Untuk tabel partitioned: `ALTER TABLE ... RECOVER PARTITIONS`, lalu (opsional) `REFRESH`.

**Varian partitioned untuk pandas** (`_write_subprocess_partitioned`)

1. `_validate_partition_not_null`: kolom partition tidak boleh NULL.
2. Kelompokkan baris per kombinasi partisi:
   - satu kolom partition → `dictionary_encode()` Arrow (efisien),
   - beberapa kolom → `drop_duplicates()` pandas.
3. Bentuk folder lokal `col=val/...`. Nilai boolean ditulis `true`/`false`; nilai null ditulis `__HIVE_DEFAULT_PARTITION__` (konvensi Hive).
4. Filter tabel Arrow per kelompok (`pa.compute.equal` + `and_`), tulis file per kelompok dalam potongan 256 MB.
5. Upload seluruh folder staging sekaligus dengan `hdfs dfs -put -f`.

**Varian partitioned untuk polars** (`_write_subprocess_partitioned_pl`)

1. `df.group_by(partition_by, maintain_order=True)`.
2. Untuk setiap kelompok: `hdfs dfs -mkdir -p` path partisi → buang kolom partition → teruskan ke `_write_subprocess_pl`.

> **Catatan:** varian polars menjalankan mkdir + put **per kelompok**, sehingga memanggil subprocess lebih banyak daripada varian pandas.

#### 5.6.11 Helper HDFS

Semua helper memanggil `subprocess.run(["hdfs", "dfs", ...])` dengan `capture_output=True`.

| Fungsi | Tugas |
|---|---|
| `_hdfs_list_files(path)` | `ls -R`, melewati `_SUCCESS` dan file `.crc`. |
| `_hdfs_cp_files(src_files, target)` | Salin file secara flat, dengan rename `pyla_{ts}_{i}.ext`. |
| `_hdfs_cp_with_structure(src, target)` | Salin dengan **mempertahankan subfolder partisi** (`year=2024/month=1/...`). Output `ls -R` di-parse dengan regex 8 field. |
| `_hdfs_put(local, dest)` | Upload file lokal. |
| `_hdfs_mkdir(path)` | `-mkdir -p`. |
| `_get_table_location(cursor, table)` | Cari baris `Location:` di `DESCRIBE FORMATTED`, lalu `resolve_hdfs_path()`. |
| `_parse_db_table_from_hdfs(path)` | Menyusun ulang `db.table` dari path HDFS: buang namespace, segmen berisi `=`, dan akhiran `.db`. |

#### 5.6.12 Helper DDL & validasi

| Fungsi | Tugas |
|---|---|
| `_table_exists()` | `SHOW TABLES IN db LIKE 'table'`. |
| `_create_table()` | Membuat tabel dari `build_create_table_sql(table, df, partition_by)`. |
| `_drop_table()` | Drop tabel + kosongkan cache. |
| `_safe_drop()` | Seperti `_drop_table`, tetapi error diabaikan. |
| `_invalidate_metadata()` | `INVALIDATE METADATA`, error diabaikan. |
| `_validate_inputs()` | Cek tipe df (pandas/polars), tidak kosong, nama tabel, mode valid, kolom partition ada di df. |
| `_coerce_timestamp_partition_cols()` (+ varian `_pl`) | Deteksi kolom `datetime64` **atau** string yang cocok dengan `_DT_LIKE_STR_RE`, format ke `%Y-%m-%d %H:%M:%S`, lalu ganti `:` → `%3A`. Lihat [5.6.3](#563-public-write). |
| `_validate_key_columns()` | `key_columns` upsert tidak kosong dan semuanya ada di df. |

### 5.7 `core/dataframe.py`

Wrapper lazy di sekitar hasil query Impala. Ada tiga kelas.

#### `LazyPandasResult`

Objek yang dikembalikan `ImpylaDataFrame.to_pandas()` untuk query jenis `select`. **Query belum dijalankan** sampai salah satu hal berikut terjadi:

| Pemicu | Yang terjadi |
|---|---|
| Method modifier: `limit(n)`, `head(n=5)`, `tail(n=5, order_by=...)`, `sample(n=10)` | Membangun SQL subquery lewat `query_builder` (`build_limit_subquery_sql` dan sejenisnya), lalu mengeksekusinya → `ImpylaPandasFrame`. |
| Atribut DataFrame diakses (`__getattr__`, `__len__`, `__iter__`, `__getitem__`, dst.) | `_get_df()` menjalankan query penuh dan menyimpan hasilnya (cache). |

- `tail()` **wajib** diberi `order_by`.
- `sample()` menjalankan `COUNT(*)` dulu untuk menghitung persentase `TABLESAMPLE SYSTEM(x%)`, lalu `ORDER BY RAND() LIMIT n`.

#### `LazyPolarsResult`

Versi polars dari kelas di atas. Perilakunya identik, hasilnya `pl.DataFrame`.

#### `ImpylaDataFrame`

Dibuat oleh `session.sql()`. Menyimpan `cursor`, `table_manager` dan `query`.

| Method | Perilaku |
|---|---|
| `to_pandas(...)` | Lihat penjelasan di bawah tabel. |
| `to_polars()` | Sama dengan `to_pandas`, versi polars. `direct` → `pl.DataFrame`; `select` → `LazyPolarsResult`. |
| `to_parquet(...)` | Diteruskan penuh ke `DataExporter.to_parquet()`. Parameter: `output_path`, `show_progress`, `col_chunk_size`, `key_col`, `max_ctas_workers=3`, `row_group_size=1_000_000`, `skip_safety_check=False`. |
| `write(table_name, mode="append", partition_by, refresh, show_progress)` | Menutup cursor dulu, lalu `TableManager.write_from_query()` (jalur CTAS). |
| `exec()` | Menjalankan query tanpa mengambil hasil, untuk DDL/DML tanpa result set. |

**`to_pandas(max_columns=_NOTSET, max_rows=_NOTSET, float_format=_NOTSET, convert_dtypes=False)`**

1. `detect_query_type(query)` menentukan jalurnya:
   - **`direct`** (SHOW, DESCRIBE, INSERT, DDL, dll.): eksekusi langsung → nama kolom dari `cursor.description` → `_execute_to_df()` → `ImpylaPandasFrame`.
   - **`select`** (SELECT, WITH): probe `SELECT * FROM (query) __schema_only LIMIT 0` hanya untuk nama kolom → `LazyPandasResult`.
2. Opsi tampilan (`max_columns`, `max_rows`, `float_format`) disimpan di `ImpylaPandasFrame._display_opts` dan hanya berpengaruh saat DataFrame ditampilkan.
3. Error `Memory limit exceeded` diubah menjadi `RuntimeError` dengan saran: kurangi kolom, atau pakai `.to_parquet(col_chunk_size=...)`.

> ⚠️ **`write()`:** docstring menyebut `partition_by` "not supported", padahal kodenya tetap meneruskan parameter itu. Ketidakcocokan kecil.

> ⚠️ **`exec()` punya bug:** method ini memakai `self._suppress_transport_warn` yang tidak pernah di-set di `__init__`. Akibatnya muncul `AttributeError` saat terjadi `TTransportException`.

### 5.8 `core/data_exporter.py`

Mesin export untuk `to_pandas`, `to_polars` dan `to_parquet`.

| Fungsi | Tugas |
|---|---|
| `iter_cursor_chunks(cursor, columns, rows_per_file)` | Generator `fetchmany()` → potongan DataFrame. **Saat ini hanya dipakai test**; sisa desain lama sebelum v0.1.38. |
| `_extract_db_table(query)` | Regex `FROM db.table` pertama → `(db, tbl)`. Dipakai `to_parquet` untuk safety check dan deteksi partisi. |

#### `to_pandas` path: `_execute_to_df`

1. `cursor.execute(final_sql)` + `cursor.fetchall()`. **Semua baris masuk ke RAM**, jadi hasil besar berisiko OOM. Error `Memory limit exceeded` mendapat pesan khusus.
2. `build_impala_to_pandas_dtype_map(cursor.description)` → pemetaan tipe.
3. Bangun `ImpylaPandasFrame(rows, columns)` dan set `_display_opts`.
4. Jika `convert_dtypes=True`: `_apply_dtypes()` meng-cast tiap kolom sesuai pemetaan (nullable `Int8`/`Int16`/`Int32`/`Int64`, `float64` dari object, dst.). Jika cast gagal, muncul **warning dan kolom dibiarkan object**, bukan error (fallback sejak v0.1.30).
5. `_restore_timestamp_cols()`: kolom object berpola `YYYY-MM-DD HH%3AMM%3ASS` di-`unquote`, lalu `pd.to_datetime`.

#### `to_polars` path: `_execute_to_polars_df` + `_build_polars_df`

- Alurnya sama, hasilnya `pl.DataFrame`.
- **Kolom DECIMAL** ditangani khusus: nilai `Decimal` Python → string dengan skala yang benar → `str.to_decimal().cast(pl.Decimal(p,s))`. Di polars lama yang belum punya `pl.Decimal`, kolom tetap string.
- Cast dilakukan bertingkat: sekaligus dulu, lalu per kolom bila gagal. Satu kolom yang gagal tidak membatalkan kolom lain.
- `_restore_timestamp_cols_polars()` adalah versi polars dari decode timestamp.

#### `to_parquet`

```
to_parquet(query, conn_manager, output_path, show_progress,
           col_chunk_size, key_col, max_ctas_workers, row_group_size,
           skip_safety_check)
```

**1. Validasi query.** `_extract_db_table(query)` mewajibkan pola `db.table` setelah `FROM`. Tidak ada → `ValueError`.

**2. Safety check** (`_check_query_safety`, dilewati bila `skip_safety_check=True`):

- Query luar **harus punya `WHERE`**. Subquery dibuang dulu lewat `_strip_subqueries` (menghapus isi dalam kurung). Tanpa `WHERE` → `ValueError`, dengan pesan berbeda untuk tabel partitioned dan non-partitioned. Solusi: tambahkan `WHERE` atau set `skip_safety_check=True`.
- Jika kolom partition dipakai dalam `IN (a, b, ...)` dengan lebih dari satu nilai, Pyla menghitung folder dan file Parquet yang cocok di HDFS (`_count_hdfs_partition_files`; nama folder di-`unquote` dulu), lalu **mencetak warning**. Export tetap berjalan.

**3. Mode single** (`col_chunk_size=None`) → `_to_parquet_single`

1. Buat tabel temp `dpa.__export_{timestamp}`.
2. Probe kolom dengan `LIMIT 0`; cari kolom partition lewat `_get_partition_cols` (`SHOW PARTITIONS`).
3. Jika tabel partitioned, pakai **shadow column**: `SELECT ..., col AS __pyla_col ...` lalu `PARTITIONED BY (__pyla_col)`. Kolom partition asli tetap tertulis di file Parquet sebagai kolom biasa, dan struktur folder partisi tetap terbentuk.
4. `hdfs dfs -get <location> <output_path>` → rename folder hasil menjadi `output_path/<tbl>` → hapus `_impala_insert_staging` → untuk tabel non-partitioned, ratakan subfolder → kembalikan daftar file `.parq/.parquet`.
5. Blok `finally`: `DROP TABLE IF EXISTS` tabel temp. Jika drop gagal → warning `RuntimeError`.

> ⚠️ Database `dpa` untuk tabel temp ditulis **hardcoded**.

**4. Mode column-chunked** (`col_chunk_size=N`, untuk tabel sangat lebar, 300+ kolom) → `_to_parquet_col_chunked`

*Persiapan*

- `key_col` **wajib** diisi (string atau list). Kolom ini dipakai untuk `ORDER BY` di setiap CTAS, supaya urutan baris sama di semua potongan. Impala tidak menjamin urutan tanpa `ORDER BY`.
- `_build_col_groups()` memecah kolom menjadi kelompok berisi paling banyak N kolom:
  - key column non-partition ditambahkan di depan setiap kelompok,
  - kolom partition ikut di setiap kelompok, beserta alias `col AS __pyla_col`.

*Pekerjaan per kelompok* (`ThreadPoolExecutor(max_workers=max_ctas_workers)` → `_ctas_download_worker`)

1. Buat **`ConnectionManager` baru untuk setiap thread**. Ini disengaja: satu transport Thrift tidak thread-safe, jadi worker tidak boleh berebut cursor session utama.
2. CTAS `SELECT <kolom kelompok> FROM (SELECT <kolom kelompok> FROM (query) ORDER BY key_cols) __ordered` ke tabel temp `dpa.__export_{ts}_c{idx}`.
3. `hdfs dfs -get`, lalu pindahkan file ke folder `__chunk_{idx}_{ts}`.
4. Blok `finally`: drop tabel temp dan tutup koneksi worker.

*Penggabungan* (`_merge_col_chunks_streaming`, setelah semua kelompok selesai)

1. Per partisi (jika partitioned) atau sekaligus: gabungkan file tiap kelompok menjadi `__concat.parquet` dengan ukuran row group `row_group_size`.
2. **Gabungkan secara posisional per indeks row group.** Jumlah row group di semua kelompok harus sama; jika berbeda → `RuntimeError` ("pastikan key_col menghasilkan stable sort").
3. `_horizontal_merge()` menggabungkan kolom berdampingan: tambahkan kolom yang belum ada, lalu `select` sesuai urutan `all_cols`. Shadow column `__pyla_` otomatis terbuang karena tidak ada di `all_cols`.
4. Tulis hasil sebagai `pyla_{ts}_{rg:04d}.parq` (snappy), dengan `gc.collect()` di setiap iterasi untuk membatasi RAM.
5. Blok `finally`: hapus semua folder `__chunk_*`.

Karena penggabungan dilakukan per row group, puncak pemakaian RAM lokal tetap kecil, sekitar 500 MB untuk concat + merge.

### 5.9 `core/table_inspector.py`

Diakses lewat `session.inspect(table)`.

| Method | Hasil | Catatan |
|---|---|---|
| `_get_full_schema(cursor)` | `(data_cols, part_cols)`, berupa list `(name, TYPE)` | Dari `DESCRIBE` + `SHOW PARTITIONS`. Kolom sebelum marker `#` adalah kolom partition. |
| `count()` | jumlah baris | `SELECT COUNT(*)`. |
| `columns()` | DataFrame `[column_name, data_type, is_partition]` | |
| `info()` | `InfoResult` | 3 query: `DESCRIBE`, `DESCRIBE FORMATTED` (storage format & lokasi), `COUNT`. Punya `.meta` dan `.schema` (pd.DataFrame), `_repr_html_()` untuk Jupyter dan `__repr__` teks untuk terminal. |
| `head(n, columns)` | preview baris awal | |
| `tail(n, order_by, columns)` | preview baris akhir | `order_by` wajib. |
| `sample(n, columns)` | sampel acak | `COUNT` dulu → `TABLESAMPLE SYSTEM(pct)` → `ORDER BY RAND() LIMIT n`. |
| `describe(col_chunk_size=50)` | statistik ala `pandas.describe()` | count, null_count, null_pct, mean, std, min, max. Dijalankan **per 50 kolom** (satu query agregat per kelompok) lalu digabung, supaya tidak OOM di tabel lebar. Mean/std hanya untuk kolom numerik. |
| `duplicate_check(key_columns)` | baris duplikat | `GROUP BY keys HAVING COUNT(*) > 1 ORDER BY duplicate_count DESC`. |

> **Tips:** parameter `columns` di `head`, `tail` dan `sample` berguna untuk menghindari OOM di tabel lebar.

### 5.10 `batch/batch_inserter.py`

Bulk insert dari folder berisi file Parquet lokal, memakai **pipeline producer-consumer**.

**Cara memakai**

- Objek dibuat oleh `session.bulk_insert(target_table, mode, batch_size, refresh, show_progress, safety_memory_factor=0.7, auto_alter=True)`.
- `process(fn)` menambahkan transformasi `df` yang dijalankan di setiap batch. Mendukung method chaining.
- `from_parquet(directory, pattern=None)` memulai proses.

**Langkah `from_parquet`**

1. Cari file `*.parq` dan `*.parquet` (rglob, terurut; `pattern` opsional).
2. Tentukan `batch_size`: dari argumen user, atau otomatis lewat `advise_batch_size()`.
3. **Chunk pertama** ditulis lewat `session.write(df, ..., refresh=False, show_progress=False, auto_alter=...)`. Ini **satu-satunya chunk yang melewati schema check**, sekaligus untuk mendapatkan `hdfs_location` tabel tujuan. Setelah itu `num_upload_workers` consumer thread (default 3) dijalankan.
4. **Chunk ke-2 dan seterusnya**: `df.to_parquet(tmp)` secara lokal, lalu masuk ke `queue.Queue(maxsize=8)`. Ukuran queue membatasi producer (backpressure).
5. **`_consumer`** (di setiap worker thread): ambil file dari queue → `hdfs dfs -put` → hapus file temp. Jika error: simpan ke list `errors` dan set event `cancel`, sehingga semua worker berhenti dengan bersih.
6. Blok `finally`: kirim sentinel ke setiap worker, lalu `join`.
7. Jika ada error, error pertama dilempar. Jika `refresh=True`, `session.refresh()` dijalankan **sekali** di akhir.

> **Catatan:** kelas ini mengakses `self._session._table_manager` (atribut private objek lain). Coupling ini sengaja diterima agar logika tidak terduplikasi.

### 5.11 `utils/query_builder.py`

**Semua SQL dirakit di sini** sebagai pure function, sehingga mudah di-test tanpa koneksi.

**Mapping dtype**

- `PANDAS_TO_IMPALA_TYPE` / `POLARS_TO_IMPALA_TYPE`: dict dtype → tipe Impala.
  - Unsigned int di-upcast (misalnya `uint8` → `SMALLINT`).
  - `object`, `binary`, `category` dan `timedelta64` → `STRING`.
- `map_dtype(dtype, series=None)`: fungsi inti pemetaan.
  - Kolom `object` berisi `Decimal` → **deteksi otomatis `DECIMAL(precision, scale)`** dari sampel maksimal 10.000 nilai (`random_state=42`), precision dibatasi 38.
  - polars `Decimal` → langsung `DECIMAL(p,s)`.
  - datetime → `TIMESTAMP`. Tipe tak dikenal → `STRING`.

**Kelompok fungsi lainnya**

| Kelompok | Fungsi |
|---|---|
| Nama tabel | `parse_table_name("db.tbl")`. Nama tabel temp bertimestamp: `build_staging_table_name` (`__staging_...`), `build_new_table_name` (`__new_...`), `build_migration_table_name` (`__migrate_...`), `build_delete_table_name` (`__delete_...`). |
| DDL | `build_create_table_sql` (CREATE TABLE IF NOT EXISTS, kolom dari `map_dtype`, opsional PARTITIONED BY, `STORED AS PARQUET`, `TBLPROPERTIES ('transactional'='false')`), `build_drop_table_sql`, `build_check_table_exists_sql` (SHOW TABLES IN ... LIKE), `build_invalidate_metadata_sql`, `build_rename_table_sql`, `build_alter_add_columns_sql`. |
| Migration | `build_partition_migration_ctas_sql` (lihat [5.6.6](#566-auto-alter-_apply_alter_data_cols--_apply_alter_part_cols)). |
| Merge upsert | `build_left_join_merge_sql`. Varian lama `build_ctas_merge_sql` (`NOT IN`) **tidak dipakai lagi oleh library**, hanya tersisa di test dan export. |
| Upsert partitioned | `build_get_distinct_partitions_sql`, `build_insert_overwrite_sql` (LEFT JOIN per partisi + filter partition di kedua sisi). |
| Inspector | `build_count_sql`, `build_head_sql`, `build_tail_sql` (ORDER BY DESC LIMIT n, lalu ASC), `build_sample_sql` (TABLESAMPLE + RAND), `build_describe_sql` (satu query agregat lebar: 6 ekspresi per kolom: count/null/avg/stddev/min/max), `build_duplicate_check_sql`. |
| Delete | `build_drop_partition_sql` (`ALTER TABLE DROP IF EXISTS PARTITION`; nilai BOOLEAN ditulis `true`/`false` tanpa kutip lewat `_fmt_partition_val_for_sql`), `build_delete_ctas_sql` (`WHERE NOT (cond)`). |
| Subquery untuk `to_pandas` | `_apply_limit` menyisipkan LIMIT langsung dan mengganti LIMIT lama di ujung query (sejak v0.1.29 tanpa wrapper subquery). Juga `build_count/limit/head/tail/sample_subquery_sql`. |
| Format nilai partisi | `_fmt_partition_val` (label), `_fmt_partition_val_for_sql` (literal SQL), `_fmt_partition_filter` (kondisi WHERE; boolean ditulis `True`/`False` tanpa kutip). |

> ⚠️ `build_sample_subquery_sql` menyisipkan `TABLESAMPLE SYSTEM(pct)` ke referensi `FROM` **pertama** memakai regex. Cara ini rapuh untuk query kompleks (lihat [9](#9-pitfalls-untuk-developer)).

### 5.12 `utils/progress.py`

Semua tampilan progres (banner, step `[ OK ]`, waktu berjalan, ringkasan) dengan warna ANSI.

| Kelas | Dipakai untuk |
|---|---|
| `OperationContext` (dataclass) | Metadata operasi: operation, table_name, total_rows, mode, key_columns, partition_by, source, start_time. |
| `_NoOpProgress` (null object) | Semua method tidak melakukan apa-apa. Dipakai saat `show_progress=False`, supaya pemanggil tidak perlu `if`. |
| `ProgressManager` | write/upsert: `start_operation`, `complete_operation`, `fail_operation`, `start_step`, `complete_step`, `fail_step`, dengan penghitung `n / total`. |
| `StreamProgressManager` | Header/chunk/ringkasan untuk streaming. **Tidak dipakai library saat ini.** |
| `ExportProgressManager` | Header export, `print_col_chunk_plan`, `print_step`, ringkasan. |
| `BulkInsertProgressManager` | Header bulk insert, satu baris per chunk, ringkasan. |
| `DeleteProgressManager` | `print_header_partition` atau `print_header_ctas`, step, ringkasan. |

### 5.13 `utils/memory.py`

Memory advisor yang sadar batas container.

| Fungsi | Cara kerja |
|---|---|
| `get_available_ram()` | Urutan sumber: cgroup **v2** (`/sys/fs/cgroup/memory.max` − `memory.current`) → cgroup **v1** (`memory.limit_in_bytes` − `memory.usage_in_bytes`; nilai `2^63-4096` berarti tanpa limit) → `psutil.virtual_memory().available`. |
| `_raw_fetch_bytes_per_row(df)` | Estimasi ukuran satu baris sebagai **tuple Python mentah** (hasil `fetchmany`): int 28 B, float 24 B, bool 28 B, datetime 56 B, string = deep size × 1,2; ditambah 8 B pointer per kolom dan 64 B overhead tuple/list per baris. |
| `advise_rows_per_file(sample_df, safety_factor=0.7, min_rows=100k, max_rows=80M, verbose)` | Puncak per baris = tuple mentah + DataFrame. Anggaran = RAM × safety. Hasil dibulatkan ke kelipatan 100 ribu dan dibatasi `[min, max]`. Mencetak laporan bila `verbose`. |

> ⚠️ Docstring `advise_rows_per_file` menyebut batas maksimal 10 juta, padahal kodenya 80 juta.

### 5.14 `utils/parquet.py`

Helper Parquet untuk jalur bulk.

| Fungsi | Tugas |
|---|---|
| `classify_schema(schema)` | Mengelompokkan kolom Arrow menjadi `{binary, decimal_int, decimal_flt}`. Decimal dengan scale 0 dianggap int. |
| `batch_to_df(batch, col_groups)` | `RecordBatch` → pandas. binary → string, decimal_int → int64, decimal_flt → float64. Memakai `to_pandas(self_destruct=True, split_blocks=True, types_mapper=...)`; mapper menjaga int tetap **nullable `Int8`/`Int32`/`Int64`**, bukan float64. |
| `advise_batch_size(first_file, safety_factor, sample_rows=500, verbose)` | Ambil sampel dari file pertama → `advise_rows_per_file`. |
| `prepare_polars_df(df)` | Cast `Binary` → String dan `Decimal` → Float64 sebelum konversi ke Arrow. |
| `iter_polars_batches(file, batch_size)` | Baca Parquet per batch: `pl.scan_parquet().slice().collect()` → Arrow → pandas. Rantai ini memperbaiki masalah int32 nullable, karena Polars → Arrow menjaga null bitmap dengan benar. |
| `advise_batch_size_polars(...)` | Versi advisor untuk sampel polars. |

### 5.15 `utils/type_mappings.py`

Pemetaan **Impala → pandas/polars**, kebalikan dari arah di `query_builder`.

| Nama | Isi |
|---|---|
| `IMPALA_TO_PANDAS_DTYPE` | tinyint → `Int8` ... bigint → `Int64`, float → float32, double → float64, boolean → boolean. Integer memakai dtype **nullable** agar NULL tidak berubah jadi float. |
| `IMPALA_TO_POLARS_DTYPE` | Serupa, ditambah string/varchar. |
| `build_impala_to_pandas_dtype_map(cursor_description)` | Dari deskripsi cursor impyla (`kolom[1]` = nama tipe). |
| `build_impala_to_polars_dtype_map(...)` | Menghasilkan `{col: (pl.DataType, is_decimal)}`. Precision/scale DECIMAL diambil dari `kolom[4]`/`kolom[5]` deskripsi cursor. Fallback `pl.String` jika polars belum punya `pl.Decimal` (`_HAS_POLARS_DECIMAL`). |

### 5.16 `utils/dataframe_option.py`

- **`_NOTSET = object()`**: penanda "parameter tidak diberikan", untuk membedakan `None` yang disengaja dari parameter yang tidak diisi. Dipakai di `to_pandas(max_columns=_NOTSET, ...)`.
- **`ImpylaPandasFrame(pd.DataFrame)`**: subclass dengan `_metadata = ["_display_opts"]`, sehingga opsi tampilan ikut terbawa saat DataFrame diolah.
  - `__repr__` dan `_repr_html_` memakai `pd.option_context(display.max_columns, display.max_rows, display.float_format, ...)` **hanya saat ditampilkan**. State global pandas dan DataFrame lain tidak terpengaruh.
  - `_to_even()` membulatkan angka ganjil ke atas (+1), karena pandas menampilkan `val//2` baris atas dan `val//2` baris bawah.

### 5.17 `utils/load_parquet.py`

`load_parquet(input_path)` membaca satu folder Parquet menjadi satu DataFrame:

1. rglob `*.parq` dan `*.parquet` (terurut). Tidak ada file → DataFrame kosong.
2. `advise_batch_size_polars(file_pertama, safety_factor=0.8)` menentukan ukuran batch.
3. Semua file dibaca per batch lewat `iter_polars_batches`, lalu `pd.concat(ignore_index=True)`.

Fungsi ini diekspor sebagai API publik: `from lisa.utility import pyla; pyla.load_parquet(...)`.

### 5.18 `utils/query_type.py`

`detect_query_type(query)` melihat kata kunci pertama query:

| Kata kunci pertama | Hasil | Artinya |
|---|---|---|
| `SELECT`, `WITH` | `select` | Bisa memindai data besar → jalur lazy + probe schema. |
| `SHOW`, `DESCRIBE`, `INSERT`, `CREATE`, `ALTER`, `DROP`, dll. | `direct` | Dieksekusi langsung. |
| kosong / tanpa kata kunci | `select` | |

### 5.19 `utils/hdfs.py`

| Fungsi | Tugas |
|---|---|
| `_get_default_fs()` (`lru_cache(1)`) | Pakai env **`PYLA_DEFAULT_HDFS`** bila ada (dinormalisasi menjadi `hdfs://...`). Kalau tidak ada, `hdfs getconf -confKey fs.defaultFS`. |
| `resolve_hdfs_path(location)` | Buang namespace lama dari `location`, tempel namespace default saat ini → path HDFS lengkap. |

`resolve_hdfs_path` **selalu menulis ulang namespace** setiap kali membaca `Location:` dari `DESCRIBE FORMATTED`, supaya path tetap benar di cluster/namespace mana pun.

### 5.20 `utils/__init__.py`

Mengekspor ulang hampir semua fungsi utils: query builder, progress, memory, parquet, type mapping, hdfs, query_type, load_parquet, `ImpylaPandasFrame` dan `_NOTSET`.

> **Catatan:** baris 23 tertulis `from.type_mappings import (...)` tanpa spasi. Ini **valid** di Python (sama dengan `from .type_mappings import ...`), tetapi membingungkan.

### 5.21 `experiment/` - integration test

- **`integration_test.py`** menguji end-to-end ke **cluster live**. Butuh Kerberos dan env `PYLA_IMPALA_HOSTNAME`.
- Memakai DB `dpa`, prefix tabel `arg_test_`, helper `_banner`/`_result` dan penghitung PASS/FAIL manual.
- Mencakup write (semua mode), upsert, delete, export SQL dan bulk insert.

### 5.22 `tests/` - 17 file unit test

- Framework: **`unittest` + `unittest.mock`** (`MagicMock`, `patch`).
- **Tidak butuh cluster.** `ConnectionManager`, cursor dan subprocess semuanya di-mock.
- File terbesar: `test_table_manager.py`, `test_data_exporter.py` (1.897 baris) dan `test_query_builder.py` (1.344 baris).
- Cakupan hampir lengkap per modul: session, connection, configs, dataframe, exporter, inspector, batch inserter dan semua utils.
- Cara menjalankan: lihat [7.4](#74-menjalankan-unit-test).

### 5.23 File pendukung root

| File | Isi |
|---|---|
| `pyproject.toml` | Package `lisa` v0.1.40; `readme = "pyla/README.md"`; `requires-python >=3.7`; exclude `development*`/`documentation*`. Dependencies: `pandas>=1.3.5,<=1.5.3`, `impyla>=0.18.0,<=0.24.0`, `pyarrow>=12.0.1,<=25.0.0`, `psutil>=5.9.0,<=5.9.5`, `polars>=0.18.4,<=1.43.0`. |
| `pipeline.yml` | Pipeline CI/CD internal (gaya Jenkins declarative). Variabel per branch (`DEV1`, `UAT1`, `master`). Tahap compile: quality gate **SonarQube** `OverallCode - mira` (hard gate) + coverage. Tahap akhir: `python -m build` → **twine upload ke Artifactory internal** (BCA). |
| `build.sh` | Zip seluruh folder (exclude mengikuti `.gitignore`) → `<nama-folder>.zip`. Alat build untuk **channel mira**. |
| `changelog.md` | Riwayat 0.1.1 → 0.1.40. Format: `versi - tanggal`, bullet `[✅]` fitur / `[❌]` bugfix, dan daftar file terdampak. |
| `README.md` (root) | Pengantar repo + rujukan ke `HANDOFF.md` dan `lisa/utility/pyla/README.md`. |
| `.gitignore` | `*.zip`, `__pycache__`, `build.sh`, `.codentic`, `dump`, dll. |

> ⚠️ **`pyproject.toml`:** path `readme = "pyla/README.md"` tidak ada di repo ini (file sebenarnya: `lisa/utility/pyla/README.md`). Konfirmasi ke tim bagaimana proses build sebenarnya. Nama package di sini (`lisa`, v0.1.40) juga berbeda dengan paket produksi yang dipublikasikan (`dpa-lisa`, v4.0.0); lihat [2.1](#21-dua-channel-satu-kode).

> ⚠️ **`pipeline.yml`:** kredensial upload tertulis plaintext di file ini, dan file ini masih mereferensikan nama `mira`.

---

## 6. Flow Utama

### 6.1 Koneksi (lifecycle ConnectionManager)

```dot
digraph {
    rankdir=TD;
    node [shape=box];

    A [style=filled, fillcolor="#d6eaff", label="ImpylaSession()"];
    B [label="ConnectionManager init"];
    C [label="baca PYLA_IMPALA_HOSTNAME"];
    D [label="connect (GSSAPI/Kerberos)"];
    E [shape=ellipse, style=filled, fillcolor="#d6ffd6", label="siap"];
    F [shape=diamond, label="get_cursor()?"];
    G [label="reconnect proaktif"];
    H [label="_RetryingCursor"];
    I [shape=diamond, label="koneksi putus?"];
    J [shape=ellipse, style=filled, fillcolor="#d6ffd6", label="hasil"];
    K [label="reconnect"];
    L [shape=diamond, label="retry sukses?"];
    M [style=filled, fillcolor="#ffd6d6", label="ImpylaConnectionError"];
    N [shape=diamond, label="close?"];
    O [shape=ellipse, style=filled, fillcolor="#ffe8cc", label="force_close (conn→transport→socket)"];

    A -> B -> C -> D -> E;
    E -> F;
    F -> G [label="idle>60s"];
    F -> H [label="normal"];
    G -> H;
    H -> I;
    I -> J [label="tidak"];
    I -> K [label="ya"];
    K -> L;
    L -> J [label="ya"];
    L -> M [label="tidak"];
    E -> N [style=dashed];
    N -> O;
}
```

Poin kunci:

- Koneksi dibuat **eager** saat `ImpylaSession()`. Jika gagal connect, objek gagal dibuat; error tidak menunggu sampai query pertama.
- Context manager `cursor()` memegang **lock global**, sehingga query dari beberapa thread dijalankan bergantian.
- `suppress_warn=True` (default) meredam log thrift/impala dan stderr selama operasi.

### 6.2 `session.write()` - DataFrame → tabel Impala

```dot
digraph {
    rankdir=TD;
    node [shape=box];

    S [style=filled, fillcolor="#d6eaff", label="session.write()"];
    V [label="validate + coerce timestamp"];
    M [shape=diamond, label="mode?"];

    C1 [shape=diamond, label="tabel sudah ada?"];
    CE [style=filled, fillcolor="#ffd6d6", label="RuntimeError"];
    C2 [label="CREATE TABLE"];

    O1 [label="drop (kalau ada)"];
    O2 [label="CREATE TABLE"];

    P [label="pre-scan schema"];
    PE [shape=diamond, label="tabel sudah ada?"];
    AC [label="auto CREATE"];
    DS [shape=diamond, label="beda schema?"];
    ERR [style=filled, fillcolor="#ffd6d6", label="ValueError: kolom hilang"];
    AL [label="ALTER ADD COLUMNS /\npartition migration"];
    AQ [shape=diamond, label="tabel ACID?"];
    ACID [label="konversi ACID → non-ACID"];

    W [label="write_parquet_to_hdfs"];
    WS [label="schema PyArrow + sample 500 baris"];
    WF [label="chunk parquet lokal (snappy)"];
    HP [label="hdfs dfs -put"];
    RP [label="RECOVER PARTITIONS + REFRESH"];
    DONE [shape=ellipse, style=filled, fillcolor="#d6ffd6", label="selesai"];

    S -> V -> M;
    M -> C1 [label="create"];
    M -> O1 [label="overwrite"];
    M -> P [label="append"];
    C1 -> CE [label="ya"];
    C1 -> C2 [label="tidak"];
    O1 -> O2;
    P -> PE;
    PE -> AC [label="tidak"];
    PE -> DS [label="ya"];
    DS -> ERR [label="kolom kurang"];
    DS -> AL [label="kolom baru"];
    DS -> AQ [label="sama"];
    AL -> AQ;
    AQ -> ACID [label="ya"];
    AQ -> W [label="tidak"];
    C2 -> W; O2 -> W; AC -> W; ACID -> W;
    W -> WS -> WF -> HP -> RP -> DONE;
}
```

Cara Pyla memecah data menjadi file:

1. Ukur `bytes_per_row` dari sampel 500 baris.
2. `rows_per_file = 256MB / bytes_per_row`.
3. `n_files = ceil(rows / rows_per_file)`.

### 6.3 Schema diff saat append (3 skenario)

Perbandingan dilakukan di `_check_schema_compatibility()`:

| Skenario | Kondisi | Perilaku |
|---|---|---|
| **A** | DataFrame punya kolom **lebih banyak** | Kembalikan daftar kolom baru → `ALTER TABLE ADD COLUMNS` (kolom data) atau **partition migration** (kolom partition). Hanya jika `auto_alter=True`; jika `False` → `ValueError`. |
| **B** | DataFrame **kekurangan** kolom yang ada di tabel | `ValueError` berisi daftar kolom yang hilang. **Selalu**, apa pun nilai `auto_alter`. |
| **C** | Tipe berbeda pada kolom yang sama | ⚠️ **Kode pengecekannya sedang di-comment out**, padahal docstring masih menjanjikan `ValueError`. |

- Nama kolom dibandingkan **tanpa memperhatikan huruf besar/kecil**.
- Tipe di df dipetakan dulu lewat `map_dtype`.

### 6.4 `session.upsert()`

```dot
digraph {
    rankdir=TD;
    node [shape=box];

    U [style=filled, fillcolor="#d6eaff", label="session.upsert()"];
    V [label="validate + coerce + pre-scan"];
    EX [shape=diamond, label="tabel ada?"];
    FC [label="CREATE + write biasa"];
    ST [label="tulis ke staging"];
    PT [shape=diamond, label="partitioned?"];
    LJ [label="LEFT JOIN CTAS\n(target + staging)"];
    DR [label="drop tabel lama"];
    RN [label="rename tabel baru → asli"];
    DP [label="SELECT DISTINCT partition"];
    IO [label="INSERT OVERWRITE\nper partisi"];
    CL [shape=ellipse, style=filled, fillcolor="#d6ffd6", label="cleanup staging"];

    U -> V -> EX;
    EX -> FC [label="tidak"];
    EX -> ST [label="ya"];
    ST -> PT;
    PT -> LJ [label="tidak"];
    PT -> DP [label="ya"];
    LJ -> DR -> RN;
    DP -> IO;
    RN -> CL;
    IO -> CL;
}
```

| Jenis tabel | Strategi |
|---|---|
| **Non-partitioned** | Seluruh tabel ditulis ulang lewat LEFT JOIN (hash join), sengaja tidak memakai `NOT IN`. |
| **Partitioned** | Hanya partisi yang key-nya muncul di data masuk yang ditulis ulang. |

Jika gagal di tengah jalan, tabel `__new_...` dan staging dibersihkan, lalu muncul `RuntimeError` yang menyebut nomor step.

### 6.5 `session.delete()`

| Cara memanggil | Untuk tabel | Alur |
|---|---|---|
| `partition={...}` | partitioned | `ALTER TABLE ... DROP IF EXISTS PARTITION (...)` per partisi → `INVALIDATE METADATA` → `REFRESH`. |
| `partition={...}` dengan kolom BOOLEAN | partitioned | Hapus folder HDFS dulu dengan `hdfs dfs -rm -r -skipTrash`, baru `DROP PARTITION`. |
| `where_sql="..."` | non-partitioned | CTAS tabel `__delete_...` dengan `WHERE NOT (kondisi)` → drop tabel asli → rename. |

- Gagal setelah drop → muncul pesan berisi langkah pemulihan manual.
- `where_sql` pada tabel partitioned → `NotImplementedError` (gunakan `partition=`).

### 6.6 `session.sql()` → `to_pandas()` / `to_polars()` (lazy)

```dot
digraph {
    rankdir=TD;
    node [shape=box];

    Q [style=filled, fillcolor="#d6eaff", label="session.sql(query)"];
    DF [label="ImpylaDataFrame\n(query belum jalan)"];
    TP [label="to_pandas()"];
    QT [shape=diamond, label="query type?"];
    EX [label="eksekusi langsung\n→ ImpylaPandasFrame"];
    PROBE [label="probe LIMIT 0\n→ nama kolom saja"];
    LZ [label="LazyPandasResult"];
    SUB [label="subquery → eksekusi"];
    FULL [shape=ellipse, style=filled, fillcolor="#d6ffd6", label="eksekusi penuh (cached)"];

    Q -> DF -> TP -> QT;
    QT -> EX [label="direct\n(SHOW/DDL)"];
    QT -> PROBE [label="select"];
    PROBE -> LZ;
    LZ -> SUB [label=".head/.tail/.limit"];
    LZ -> FULL [label="atribut df"];
}
```

- Data **tidak diambil** sampai benar-benar dibutuhkan. Inilah inti desain "lazy".
- `tail()` wajib diberi `order_by`; `sample()` menjalankan `COUNT` dulu.
- Hasil `to_pandas` berupa `ImpylaPandasFrame`. Opsi tampilan (`max_columns`, `max_rows`, `float_format`) hanya dipakai saat DataFrame ditampilkan.

### 6.7 `to_parquet()` - export ke Parquet lokal

```dot
digraph {
    rankdir=TD;
    node [shape=box];

    T [style=filled, fillcolor="#d6eaff", label="to_parquet()"];
    SC [label="safety check: WHERE wajib"];
    CC [shape=diamond, label="col_chunk_size?"];
    S1 [label="satu CTAS ke tabel temp"];
    S2 [label="partitioned → shadow column"];
    S3 [label="hdfs dfs -get"];
    K1 [label="key_col wajib"];
    K2 [label="pecah kolom → grup ≤ N\n(3 worker thread)"];
    K3 [label="CTAS per grup\n+ koneksi sendiri per thread"];
    K4 [label="download per grup"];
    K5 [label="merge posisional per row-group"];
    K6 [shape=ellipse, style=filled, fillcolor="#d6ffd6", label="output .parq + cleanup"];

    T -> SC -> CC;
    CC -> S1 [label="None"];
    CC -> K1 [label="N > 0"];
    S1 -> S2 -> S3 -> K6;
    K1 -> K2 -> K3 -> K4 -> K5 -> K6;
}
```

- **Shadow column `__pyla_`.** Kolom partition asli tetap tertulis di file Parquet. Shadow column hanya dipakai untuk membentuk struktur folder, jadi tidak ada post-processing setelah download.
- **Merge posisional** bergantung pada `ORDER BY key_col` yang stabil. Jumlah row group di semua potongan wajib sama.

### 6.8 `ImpylaDataFrame.write()` - query → tabel (CTAS)

Data **tidak pernah keluar dari Impala**.

| Mode / kondisi | Alur |
|---|---|
| `create` | CTAS langsung. |
| `overwrite` | CTAS langsung, dengan guard self-reference. |
| `append` ke tabel yang sudah ada | CTAS ke `__ctas_temp_...` (kolom dipaksa mengikuti schema tabel tujuan lewat CAST/NULL) → **salin file HDFS** temp ke lokasi tabel tujuan (dengan struktur partisi + `RECOVER PARTITIONS` bila partitioned) → drop temp. |
| `append` ke tabel ACID | Konversi ke non-ACID dulu, lalu seperti baris di atas. |

Detail lengkap ada di [5.6.4](#564-public-write_from_query---jalur-ctas).

### 6.9 `bulk_insert()` - producer-consumer

```dot
digraph {
    rankdir=LR;
    node [shape=box];

    subgraph cluster_producer {
        label="Producer · main thread";
        R [label="baca parquet", fillcolor="#d6eaff"];
        T [label="terapkan .process(fn)", fillcolor="#d6eaff"];
        C1 [shape=diamond, label="chunk 1?"];
        W1 [label="session.write\n+ schema check", fillcolor="#d6eaff"];
        LW [label="df.to_parquet (temp)", fillcolor="#d6eaff"];
    }
    subgraph cluster_consumer {
        label="Consumer";
        P1 [label="hdfs dfs -put\n(3 thread paralel)", fillcolor="#d6ffd6"];
    }
    Q [shape=ellipse, fillcolor="#fffbe6", label="queue (max 8)"];
    RF [shape=ellipse, style=filled, fillcolor="#d6ffd6", label="REFRESH"];

    R -> T -> C1;
    C1 -> W1 [label="ya"];
    C1 -> LW [label="tidak"];
    W1 -> Q;
    LW -> Q;
    Q -> P1;
    P1 -> RF;
}
```

- Schema check **hanya sekali**, di chunk 1. Chunk berikutnya tidak menambah query SQL.
- Error di consumer → event `cancel` → seluruh pipeline berhenti dengan bersih → error pertama dilempar.

### 6.10 `inspect()`

`session.inspect(table)` menghasilkan `TableInspector`:

| Method | Isi |
|---|---|
| `count()` | `COUNT`. |
| `info()` | `DESCRIBE` + `DESCRIBE FORMATTED` + `COUNT` → `InfoResult`. |
| `columns()` | Daftar kolom. |
| `head` / `tail` / `sample` | Preview baris, bisa memilih kolom. |
| `describe(col_chunk_size=50)` | Statistik per kelompok kolom. |
| `duplicate_check(keys)` | Baris duplikat berdasarkan key. |

Detail tiap method ada di [5.9](#59-coretable_inspectorpy).

---

## 7. Setup & Cara Develop

### 7.1 Requirements runtime

Library ini dirancang untuk berjalan **di dalam Cloudera Machine Learning (CML)**. Syaratnya:

1. **Python ≥ 3.7.** Dependency dipin: pandas ≤ 1.5.3, impyla, pyarrow, psutil, polars.
2. **Kerberos/KDC.** Koneksi memakai `GSSAPI` dengan service name `impala`. Di luar CML, jalankan `kinit` dengan principal yang benar.
3. **Binary `hdfs` di PATH.** Semua operasi HDFS memakai CLI lewat subprocess (`hdfs dfs -put/-get/-cp/-rm/-mkdir/-ls`, `hdfs getconf`). Tidak ada HDFS client Python.
4. **Env var:**
   - `PYLA_IMPALA_HOSTNAME` (**wajib**), format `"host:port"`, misalnya `impala.example.com:21050`.
   - `PYLA_DEFAULT_HDFS` (opsional), namespace HDFS default, misalnya `ns-bigdata`. Tanpa ini Pyla memakai `hdfs getconf -confKey fs.defaultFS`.
5. **Hak akses:** baca/tulis HDFS ke database tujuan, dan izin membuat tabel di database untuk tabel temp. Tabel temp export selalu dibuat di DB `dpa`.

### 7.2 Install untuk development (editable)

```bash
cd lisa-pyla-dev
python3 -m venv .venv && source .venv/bin/activate
pip install -e .            # instal package 'lisa' editable + dependencies
# atau minimal dependencies saja untuk menjalankan test:
pip install pandas pyarrow impyla psutil polars pytest
```

> `pip install -e .` memakai `pyproject.toml` (package `lisa`). Setelah itu `from lisa.utility import pyla` bisa dipakai.

### 7.3 Konfigurasi koneksi untuk tes manual

```bash
export PYLA_IMPALA_HOSTNAME="impala-host.example.com:21050"
# opsional:
export PYLA_DEFAULT_HDFS="ns-bigdata"
kinit user@REALM        # bila di luar CML
```

```python
from lisa.utility import pyla
s = pyla.ImpylaSession()          # TANPA env="PROD" - parameter itu deprecated
print(s.inspect("dpa.some_table").info())
s.close()
```

### 7.4 Menjalankan unit test

Unit test **tidak butuh cluster**, karena semua koneksi di-mock.

```bash
cd lisa-pyla-dev
python3 -m pytest tests/ -v                 # cara yang disarankan
# atau tanpa pytest:
python3 -m unittest discover -s tests -v
```

- Ada 17 file test. Jika ada yang gagal karena environment (misalnya versi pandas/polars), bandingkan dulu dengan test yang sudah ada. Konvensinya: `unittest.mock.patch` pada `ConnectionManager`/`cursor`.
- `tests/` mengimpor lewat path `lisa.utility.pyla.*`, jadi package harus terinstall (atau root repo ada di `PYTHONPATH`).

### 7.5 Integration test (butuh cluster)

```bash
export PYLA_IMPALA_HOSTNAME=...
python3 lisa/utility/pyla/experiment/integration_test.py
```

- Memakai DB `dpa` dan tabel berprefix `arg_test_`. Baca dulu konstanta `DB`/`TABLE_PREFIX` di file itu.
- `experiment/test/pyla_unit_test.py` saat ini **tidak bisa jalan**, karena masih mengimpor `mira`.

> ⚠️ **Jangan jalankan integration test ke production tanpa izin.**

### 7.6 Build & rilis

**Channel production (lisa)**

1. Pastikan semua perubahan sudah masuk `master` dan unit test hijau.
2. Koordinasikan dengan maintainer library `lisa`. Rilis **mengikuti siklus library tim `lisa`**; Pyla tidak bisa deploy sendiri ([2.2](#22-kenapa-ada-dua-channel)).
3. User production meng-install dari registry internal: `pip install dpa-lisa==4.0.0`. Versi terbaru selalu dikonfirmasi ke maintainer.

Bila `pipeline.yml` dipakai, alurnya: quality gate SonarQube → `python -m build` → twine upload ke Artifactory internal.

> ⚠️ Sebelum mengandalkan `pipeline.yml`, perbaiki dulu kredensial plaintext dan referensi nama `mira` di dalamnya.

**Channel development (mira, zip manual)**

```bash
./build.sh        # menghasilkan lisa-pyla-dev.zip (exclude mengikuti .gitignore)
```

1. Rename root package `lisa/` → `mira/` sesuai proses distribusi mira yang berlaku. Import user menjadi `from mira.utility import pyla`.
2. Kirim zip ke user yang membutuhkan.

### 7.7 Checklist bump versi (JANGAN sampai ada yang kelewat)

Versi tercatat di **dua tempat** dan nilainya harus sama.

1. `pyproject.toml` → `version = "x.y.z"`.
2. `lisa/utility/pyla/__init__.py` → `version = "x.y.z"`.
3. Tambah entri di `changelog.md` dengan format yang sudah ada: `x.y.z - <tanggal>`, bullet `[✅]`/`[❌]`, dan daftar file terdampak.
4. Commit message mengikuti gaya historis: `x.y.z - <tanggal> [✅] ...` (lihat `git log`).

### 7.8 Git

- Branch aktif: `master`.
- Versi dilacak lewat `changelog.md` dan commit message.

---

## 8. Referensi Type Mapping

### 8.1 DataFrame/polars → Impala (DDL create)

Lewat `query_builder.map_dtype` (`PANDAS_TO_IMPALA_TYPE`, `POLARS_TO_IMPALA_TYPE`):

| pandas dtype | Impala |
|---|---|
| int8 / Int8 | TINYINT |
| int16 / Int16 | SMALLINT |
| int32 / Int32 | INT |
| int64 / Int64 | BIGINT |
| uint8/16/32/64 (+nullable) | SMALLINT/INT/BIGINT (di-upcast) |
| float32 | FLOAT |
| float64 | DOUBLE |
| bool / boolean | BOOLEAN |
| object / string / category / binary / bytes | STRING |
| datetime64[s/ms/us/ns] | TIMESTAMP |
| timedelta64[*] | STRING |
| date32[day][pyarrow] | DATE |
| object berisi `Decimal` | **DECIMAL(p, s)** deteksi otomatis (sampel ≤ 10k, p ≤ 38) |
| polars Int8..Int64, UInt*, Float*, Boolean, String/Utf8, Binary, Date | TINYINT..BIGINT, FLOAT/DOUBLE, BOOLEAN, STRING, DATE |
| polars Decimal(p,s) | DECIMAL(p,s) |
| **tipe lain yang tak dikenal** | STRING |

### 8.2 Impala → pandas (saat fetch query, `convert_dtypes=True`)

| Impala | pandas |
|---|---|
| tinyint / smallint / int / integer / bigint | Int8 / Int16 / Int32 / Int32 / Int64 (nullable) |
| float | float32 |
| double / double precision / real | float64 |
| boolean | boolean |
| lainnya (string, timestamp, decimal, ...) | dibiarkan object / sesuai hasil fetch |

### 8.3 Impala → polars

| Impala | polars |
|---|---|
| tinyint..bigint | Int8..Int64 |
| float | Float32 |
| double/real | Float64 |
| boolean | Boolean |
| string / varchar | String (atau Utf8 di polars lama) |
| decimal | Decimal(p,s); fallback String bila polars belum punya Decimal |

### 8.4 DataFrame → PyArrow (saat tulis Parquet)

Tabel lengkapnya ada di `table_manager.py`: `IMPALA_TO_PA`, `PANDAS_TO_PA`, `POLARS_TO_PA`.

Aturan saat menulis ke tabel yang sudah ada:

1. Tipe di **schema tabel menang** (`_impala_type_to_pa`, termasuk `DECIMAL(p,s)` lewat regex).
2. Pengecualian: tipe tabel `STRING` tetapi dtype di df bukan string → pakai tipe hasil inferensi.
3. Kolom baru (belum ada di tabel) → tipe hasil inferensi dari df.
4. `DECIMAL` dari pandas ArrowDtype dipertahankan presisinya.

---

## 9. Pitfalls untuk Developer

Daftar jebakan yang sering membuat bingung saat mengembangkan atau memakai Pyla.

### 9.1 Koneksi & query

**Error transport tertelan:** `suppress_transport_warn` default `True` menelan `TTransportException`. Untuk melihat error-nya, buat session dengan `ImpylaSession(suppress_transport_warn=False)`.

**`env="PROD"` sudah deprecated:** sejak v0.1.39 semua konfigurasi lewat `PYLA_IMPALA_HOSTNAME`.

**`to_pandas()` itu lazy untuk SELECT:** query belum dijalankan sampai hasilnya dipakai. Jangan membungkus objek lazy lalu menganggap datanya sudah diambil.

**Cursor session di-lock:** query yang lama memblokir operasi lain di session yang sama. Untuk paralelisme, buat `ConnectionManager` terpisah.

**`build_sample_subquery_sql` memakai regex:** query dengan CTE atau subquery kompleks bisa mendapat hasil sampling yang tidak terduga.

### 9.2 Tabel & partition

**Tabel temp bisa tertinggal:** tabel berprefix `__staging_`, `__new_`, `__migrate_`, `__delete_`, `__ctas_temp_` dan `__export_` dibuat dan dihapus selama operasi. Jika proses di-kill di tengah jalan, tabel ini bisa tertinggal. Cek dengan `SHOW TABLES LIKE '__%'`.

**Kolom partition tidak boleh NULL:** pesan error-nya selalu "Partition columns cannot contain null values".

**Timestamp partition di-encode `%3A`:** `HH:MM:SS` tersimpan sebagai `HH%3AMM%3ASS` di HDFS, dan di-decode otomatis saat `to_pandas()`/`to_polars()`.

**`tail()` wajib `order_by`:** Impala tidak punya konsep "baris terakhir" tanpa urutan.

### 9.3 Export & pengembangan

**`to_parquet` butuh pola `db.table`:** query harus menyebut tabel sumber dalam bentuk `db.table`.

**Safety check menolak export tanpa `WHERE`:** ini perlindungan dari download satu tabel penuh. Lewati dengan `skip_safety_check=True` bila memang perlu.

**Selalu ada dua varian:** mengubah satu logika biasanya berarti mengubah varian pandas **dan** polars. Selalu grep keduanya.

**Jangan sembarangan menambah `__init__.py` di `lisa/utility/`:** bisa mengubah perilaku packaging.

---

## 10. Glosarium

| Istilah | Arti |
|---|---|
| **Pyla** | Nama library ini (modul `utility/pyla` di package `lisa`/`mira`). |
| **mira / lisa** | Channel distribusi: mira = development (zip), lisa = production (rilis tim). Lihat [2](#2-mira-vs-lisa). |
| **dpa-lisa** | Nama paket pip production di registry internal (versi saat ini 4.0.0); import tetap `lisa.utility.pyla`. |
| **CML** | Cloudera Machine Learning, platform tempat Pyla berjalan. |
| **Impala** | MPP SQL engine di atas HDFS; diakses lewat HiveServer2/Thrift. |
| **impyla** | Driver Python Thrift untuk HiveServer2 (dipakai `connection.py`). |
| **Kerberos / GSSAPI** | Autentikasi wajib untuk koneksi (`auth_mechanism="GSSAPI"`, service `impala`). |
| **CTAS** | `CREATE TABLE ... AS SELECT`, inti operasi query → tabel. |
| **Staging table** | Tabel temp `__staging_...` penampung data masuk saat upsert. |
| **Partition migration** | Teknik mengganti schema partition lewat CTAS + drop + rename, karena Impala tidak bisa meng-ALTER kolom partition. |
| **ACID / transactional table** | Tabel Impala dengan `transactional=true`; tidak didukung jalur write biasa, jadi dikonversi otomatis. |
| **Schema cache** | Cache `{table: (data_cols, part_cols)}` di `TableManager` untuk menghindari `DESCRIBE` berulang. |
| **Shadow column (`__pyla_`)** | Alias kolom saat export tabel partitioned, agar file Parquet tetap memuat kolom partition sekaligus membentuk struktur folder. |
| **`%3A` encoding** | URL-encoding `:` pada nilai partition timestamp (`HH%3AMM%3ASS`). |
| **`_NoOpProgress`** | Objek progress kosong yang dipakai saat `show_progress=False`. |
| **`ImpylaPandasFrame`** | Subclass `pd.DataFrame` dengan opsi tampilan lokal (max_columns/max_rows/float_format). |
| **`_NOTSET`** | Penanda "argumen tidak diberikan", berbeda dari `None` yang disengaja. |
| **`detect_query_type`** | Klasifikasi query: `select` (lazy) atau `direct` (langsung). |
| **Row group** | Blok baris di dalam file Parquet; penggabungan col-chunk dilakukan per indeks row group. |
| **snappy** | Kompresi Parquet yang dipakai semua tulisan Pyla. |
| **256 MB split** | Target ukuran file Parquet hasil `write()`, dihitung dari sampel 500 baris. |
