​# Pyla Docs


**Dokumentasi Pyla.**

| | |

|---|---|

| **Nama library** | Pyla (bagian dari package utility `lisa` / `mira`) |

| **Import LISA  (production)** | `from lisa.utility import pyla` |

| **Import MIRA (development)** | `from mira.utility import pyla` |

| **Paket produksi (pip)** | `dpa-lisa==4.0.0` (registry internal) |

| **Versi terakhir** | 0.1.40 (7 Desember 2026) |

| **Entry Point** | `session = pyla.ImpylaSession()` |


---


## Daftar Isi


1. [Ringkasan](#1-ringkasan)

2. [mira vs lisa](#2-mira-vs-lisa)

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


**Pyla** adalah library *low-code data management* untuk **Impala di Cloudera Machine Learning (CML)**. Library ini menjembatani **Python (pandas/polars)** dan **Impala (via HDFS + HiveServer2/Thrift)**, sehingga user tidak perlu menulis boilerplate seperti: CTAS manual, upload Parquet ke HDFS, `REFRESH`/`INVALIDATE METADATA`, partition migration, atau handling schema drift.


Kemampuan inti:


| Kategori | API | Deskripsi singkat |

|---|---|---|

| **Write** | `session.write(df, table, mode=...)` | Tulis pandas/polars DataFrame → tabel Impala via HDFS Parquet (mode `create`/`append`/`overwrite`) |

| **Upsert** | `session.upsert(df, table, key_columns=[...])` | Update-or-insert berdasarkan key columns |

| **Delete** | `session.delete(table, partition=...)` / `where_sql=...` | Drop partition atau delete row via CTAS rewrite |

| **Bulk Insert** | `session.bulk_insert(...).from_parquet(dir)` | Load file Parquet besar via pipeline producer-consumer |

| **Query** | `session.sql(query)` | Query → `ImpylaDataFrame` lazy → `.to_pandas()` / `.to_polars()` / `.to_parquet()` / `.write()` / `.exec()` |

| **Inspect** | `session.inspect(table)` | `info()`, `count()`, `columns()`, `head/tail/sample()`, `describe()`, `duplicate_check()` |

| **Utility** | `load_parquet(path)` | Baca folder Parquet (`.parq`/`.parquet`) jadi pandas DataFrame dengan batch sizing otomatis |


Fitur "otomatis" yang menjadi pembeda:


| Fitur | Keterangan |

|-------|-----------|

| **Auto schema-drift** | Saat `append`: kolom baru di DataFrame → `ALTER TABLE ADD COLUMNS` atau partition migration otomatis (bisa dimatikan dengan `auto_alter=False`) |

| **Auto ACID → non-ACID** | Tabel transactional terdeteksi saat write/upsert dan otomatis dikonversi |

| **Auto DECIMAL(p,s)** | Deteksi dari nilai `Decimal` Python saat create tabel baru |

| **Auto timestamp partition encoding** | Nilai partition bertipe timestamp di-encode (`:` → `%3A`) agar kompatibel path HDFS, dan didecode otomatis saat export |

| **Memory-aware batching** | Ukuran batch/chunk dihitung dari RAM container yang tersedia (cgroup-aware) |

---


## 2. MIRA vs LISA


Ini adalah konteks paling penting untuk dipahami developer, karena menjelaskan **kenapa kode ini tidak bisa rilis mandiri** dan **kenapa ada dua nama package** untuk kode yang sama.


### 2.1 Dua channel, satu kode


| | **mira** | **lisa** |

|---|---|---|

| **Peran** | Channel **development** | Channel **production** |

| **Import user** | `from mira.utility import pyla` | `from lisa.utility import pyla` |

| **Cara distribusi** | **Zip manual** dari maintainer (mis. `lisa-pyla-dev.zip` di root repo, di-build dengan `build.sh`) | Rilis resmi **bersama library tim bernama `lisa`** |

| **Siapa yang pakai** | User yang butuh fitur pyla **terbaru** sebelum rilis lisa berikutnya | User production / lingkungan yang stabil |

| **Deploy** | Tidak pernah di-deploy ke production; hanya artifact zip | Di-deploy bersama pipeline rilis tim `lisa` |

| **Install oleh user** | Zip manual (bukan pip) | `pip install dpa-lisa==4.0.0` |


> **Catatan nama paket:** package yang dipublikasikan ke registry internal bernama **`dpa-lisa`** (versi saat ini **4.0.0**), tetapi setelah di-install modul tetap diimpor sebagai `lisa.utility.pyla`.([7.6](#76-build--rilis)).


### 2.2 Kenapa ada dua channel?


Pyla **menempel di library tim bernama `lisa`**. Maintainer pyla tidak bisa men-deploy perubahan pyla secara terus-menerus ke production, karena **harus menunggu deploy `lisa` terlebih dahulu** (siklus rilis milik tim). Akibatnya:


1. Perubahan pyla yang sudah selesai di-test **menunggu** ikut rilis `lisa` berikutnya.

2. Selama masa tunggu itu, kalau ada user yang mendesak butuh versi terbaru, maintainer memberikan **build `mira`** (zip, install manual) sebagai jalan tengah.

3. Jadi: **`mira` = "versi terbaru yang sudah jadi tapi belum masuk production"; `lisa` = "versi production yang sudah rilis resmi bersama tim"**.


### 2.3 Dampak bagi developer


**Kode sumber identik**, hanya nama root package yang berbeda (`mira/` vs `lisa/`). Struktur internalnya sama: `utility/pyla/...`. Import path berbeda sesuai channel: di repo ini root package saat ini bernama **`lisa`** (`lisa/utility/pyla/`), sedangkan build/channel mira memakai root package **`mira`** (`mira/utility/pyla/`). 


Saat prepare zip mira: pastikan root folder/package di-rename ke `mira` dan semua import internal tetap relatif (`from .session import ...`), sehingga tidak ada perubahan kode yang diperlukan selain nama folder root.


---


## 3. Struktur Proyek


```

lisa-pyla-dev/

├── lisa/                          # root package (channel production)

│   ├── __init__.py                # KOSONG (hanya penanda package)

│   └── utility/

│       └── pyla/                  # ===== LIBRARY INTI =====

│           ├── __init__.py        # export publik: ImpylaSession, load_parquet, version

│           ├── configs.py         # baca config koneksi Impala dari env var

│           ├── connection.py      # ConnectionManager + retry/reconnect + cursor wrapper

│           ├── session.py         # ImpylaSession - facade utama (entry point user)

│           ├── README.md          # dokumentasi user

│           ├── batch/

│           │   └── batch_inserter.py   # pipeline producer-consumer bulk insert

│           ├── core/

│           │   ├── table_manager.py    # Core library (write/upsert/delete/CTAS)

│           │   ├── dataframe.py        # ImpylaDataFrame + lazy result (to_pandas/to_polars)

│           │   ├── data_exporter.py    # Export query → pandas/polars/parquet

│           │   └── table_inspector.py  # Inspect/profiling tabel

│           └── utils/

│               ├── query_builder.py    # Semua SQL builder + mapping dtype → Impala

│               ├── progress.py         # Display progres (step-by-step, banner, summary)

│               ├── memory.py           # Memory advisor (cgroup-aware RAM)

│               ├── parquet.py          # Helper baca/tulis Parquet + batch sizing

│               ├── type_mappings.py    # Mapping Impala type → pandas/polars dtype

│               ├── dataframe_option.py # ImpylaPandasFrame (subclass pandas utk display opts)

│               ├── load_parquet.py     # Utility load_parquet()

│               ├── query_type.py       # Deteksi SELECT vs direct query

│               └── hdfs.py             # Resolve_hdfs_path() (namespace dinamis)

│           

├── tests/                         # 17 file unit test (unittest + mock, tanpa cluster)

├── pyproject.toml                 # metadata package "lisa" v0.1.40 + dependencies

├── build.sh                       # build zip distribusi (mira channel)

└── changelog.md                   # riwayat versi 0.1.1 → 0.1.40

```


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


Prinsipnya: **`ImpylaSession` adalah satu-satunya facade yang dipakai user**, semua operasi lewat sana. 


**`ConnectionManager` dipakai bersama (shared)** oleh semua manager dalam satu session dengan satu koneksi TCP/Thrift ke Impala. 


**`TableManager` adalah otak write-path** paling besar dan paling sering berubah. **Semua SQL dirakit di `query_builder.py`** (pure function, mudah di-unit test), manager tinggal eksekusi. 


**Semua operasi HDFS lewat subprocess CLI `hdfs dfs`**, bukan library HDFS client, butuh binary `hdfs` di PATH + Kerberos ticket (lihat [7.1](#71-requirements-runtime)). **`utils/progress.py` memisahkan urusan tampilan** dari logika; semua manager menerima objek progress (atau `_NoOpProgress` saat `show_progress=False`).


### 4.2 Keputusan desain


| Keputusan | Alasan |

|---|---|

| Write via **HDFS Parquet + subprocess `hdfs dfs -put`**, bukan `INSERT` row-per-row | Impala tidak efisien untuk insert baris kecil-kecil; Parquet + batch put jauh lebih cepat dan menjadi format native Impala |

| **CTAS** untuk query →  table (`write_from_query`) | Data tidak pernah keluar dari Impala → jauh lebih cepat daripada fetchmany streaming |

| **Staging table + rename** untuk upsert/delete | Memberikan perilaku "atomic" dari sisi user (Impala tidak punya UPDATE/DELETE row-level yang efisien) |

| **Schema cache** di `TableManager._schema_cache` | Menghilangkan round-trip `DESCRIBE` berulang di dalam loop write/upsert |

| **Retry + idle-reconnect** di `ConnectionManager` | Koneksi Thrift ke Impala sering putus saat idle, idle_timeout 60 dtk memicu reconnect |

| **Suppress log thrift/impala + stderr** (`_quiet_transport`) | Library impala/thrift sangat noisy; user biasa tidak butuh stacktrace thrift |

| **File Parquet dipecah ~256 MB** berdasarkan sampling 500 baris pertama | Menghindari file kecil terlalu banyak (metadata overhead) sekaligus file raksasa |

| **`__pyla_` shadow column** saat export tabel partitioned | Kolom partition tetap tertulis di dalam file parquet (sebagai kolom data biasa), struktur folder tetap ada → tidak perlu post-processing setelah download |

| **Timestamp partition di-encode `%3A`** | Karakter `:` bermasalah di path HDFS/partition spec; encoding URL-safe + auto-decode saat export |


---


## 5. Penjelasan Per File


> Format tiap file: **tujuannya**, **isi utama (kelas/fungsi)**, dan **catatan implementasi**.


### 5.1 `lisa/__init__.py`


Kosong. Hanya penanda package `lisa`. Semua kode ada di `lisa/utility/pyla/`.


### 5.2 `lisa/utility/pyla/__init__.py`


```python

from .session import ImpylaSession

from .utils.load_parquet import load_parquet

version = "0.1.40"

__all__ = ["ImpylaSession", "load_parquet", "version"]

```


Surface API publik library hanya `ImpylaSession`, `load_parquet`, dan `version`. ⚠️ `version` di sini harus **disinkronkan manual** dengan `pyproject.toml` (lihat [7.7](#77-checklist-bump-versi-jangan-sampai-ada-yang-kelewat)).


### 5.3 `configs.py`


Fungsi tunggal `get_impala_config()` membaca env var **`PYLA_IMPALA_HOSTNAME`** (format `"host:port"`) dengan `rsplit(":", 1)`. Bila env var belum diset, fungsi melempar `ValueError`.


Sejak **v0.1.39**, tidak ada lagi `IMPALA_DEV_CONFIG`/`IMPALA_PROD_CONFIG` - semuanya lewat env var ini. Parameter `env` di `ImpylaSession`/`ConnectionManager` sudah deprecated (masih diterima demi backward compatibility, hanya memunculkan `DeprecationWarning`).


### 5.4 `connection.py`


Mengelola **siklus hidup koneksi Impala**.


**`_quiet_transport()`**: redam log thrift/impala yang noisy + suppress stderr. **`ImpylaConnectionError`**: exception standar saat koneksi gagal setelah retry habis. **`_RetryingCursor`**: cursor otomatis reconnect sekali saat koneksi putus. 


**`ConnectionManager`**: kelas utama, koneksi dibuat eager saat konstruktor, idle >60 detik memicu reconnect otomatis, cursor di-lock serialisasi thread (`threading.Lock`).


### 5.5 `session.py`


**Facade utama.** Semua method user bermula di sini.


| Method | Delegasi ke | Catatan |

|---|---|---|

| `__init__` | `ConnectionManager` + `TableManager` | koneksi **eager** di konstruktor |

| `refresh` | `TableManager.refresh` | `REFRESH` manual |

| `sql` → `ImpylaDataFrame` | `ConnectionManager.get_cursor()` | lazy; query belum jalan |

| `inspect` → `TableInspector` | langsung | |

| `write` | `TableManager.write` | `data` bisa pandas, polars, atau `ImpylaDataFrame` |

| `upsert` | `TableManager.upsert` | `ImpylaDataFrame`/polars dikonversi ke pandas |

| `delete` | `TableManager.delete` | `partition` XOR `where_sql` |

| `bulk_insert` → `BatchInserter` | `BatchInserter` | method chaining |

| `close` | `ConnectionManager.close` | |

| `__enter__` / `__exit__` | | support `with` |


Catatan: `_transport_error_ctx()` menelan `TTransportException` (default `True`). error transport bisa hilang diam-diam; reproduce dengan `suppress_transport_warn=False`.


### 5.6 `core/table_manager.py`


**Core library.** Semua operasi tulis (write/upsert/delete/CTAS) hidup di sini. dibagi per concern:


#### 5.6.1 Konstanta & tabel mapping


- `_MAX_PARQUET_FILE_SIZE = 256 MB` - target ukuran file Parquet per chunk.

- `_VALID_MODES = {"create", "append", "overwrite"}`.

- `_WRITE_STEP_COUNTS = {"create": 3, "append": 3, "overwrite": 4}` - jumlah step progress default (append bisa dinamis).

- `_DECIMAL_RE` - deteksi string tipe `DECIMAL(p,s)`.

- `_DT_LIKE_STR_RE` - deteksi string yang berpola `YYYY-MM-DD HH:MM:SS` (untuk coercion partition timestamp).

- Tiga dict konversi tipe: `IMPALA_TO_PA`, `PANDAS_TO_PA`, `POLARS_TO_PA` → `pyarrow.DataType`. `PANDAS_TO_PA` mencakup nullable dtype (`Int8`...`UInt64`), semua resolusi `datetime64[s/ms/us/ns]`, dan `date32[day][pyarrow]`.


#### 5.6.2 Schema cache


Cache schema disimpan di `_schema_cache` dengan bentuk `{table_name: (data_cols, part_cols)}`, value berupa dict `{nama_kolom: IMPALA_TYPE}`; diakses lewat `_cache_schema()`, `_get_cached_schema()`, dan `_invalidate_cache()`.


**Cache invalid otomatis** dipanggil setelah DDL yang mengubah schema: `_drop_table()`, `_apply_alter_data_cols()`, `_apply_alter_part_cols()`, rename setelah upsert non-partitioned, dan CTAS append existing.


`_get_table_schema(cursor, table_name)` cache-aware: slow path-nya menjalankan `SHOW PARTITIONS` (untuk tahu kolom mana yang partition - kolom sebelum marker `#Rows`) + `DESCRIBE`, memisahkan `data_cols` vs `part_cols`, lalu menyimpan hasilnya ke cache.


#### 5.6.3 Public: `write()`


Flow (detail di [6.2](#62-sessionwrite---dataframe--tabel-impala)):


1. `_validate_inputs()` - df tidak kosong, tipe benar, mode valid, kolom partition ada di df.

2. `_coerce_timestamp_partition_cols()` - ubah kolom partition bertipe timestamp jadi string ter-encode `%3A` (pandas & polars punya varian terpisah).

3. Bila mode `append`: `_pre_scan_append()` → hitung perbedaan schema **sebelum** progress dimulai (memungkinkan jumlah step akurat).

4. Buat `ProgressManager` (atau `_NoOpProgress`).

5. Dispatch ke `_handle_create` / `_handle_append` / `_handle_overwrite`.

6. Success → `progress.complete_operation(total_files)`; exception → `fail_operation` + re-raise.


#### 5.6.4 Public: `write_from_query()` - jalur CTAS


Dipanggil oleh `ImpylaDataFrame.write()` (data tidak pernah keluar dari Impala):


- Validasi mode; cek `target_exists` dan `is_acid` (untuk append).

- **Null check partition**: bila `partition_by` diisi, jalankan `SELECT SUM(CASE WHEN col IS NULL...)` terhadap query; kalau ada null → `ValueError` (partition column tidak boleh NULL).

- Dispatch:

  - `create` → `_handle_ctas_create` (tabel harus belum ada).

  - `overwrite` → `_handle_ctas_overwrite` - **ada guard self-reference**: nama target tidak boleh muncul di query (cek regex setelah strip backtick/kutip), karena CTAS overwrite + baca tabel yang sama tidak aman.

  - `append` + tabel ada → `_handle_ctas_append_existing`: CTAS ke tabel temp `__ctas_temp_{tbl}_{timestamp}` dengan `match_target_order=True` (kolom dipaksa ikut urutan & tipe target; kolom hilang → `CAST(NULL AS type)`), lalu **copy file HDFS** temp → lokasi target (`_hdfs_cp_files` flat, atau `_hdfs_cp_with_structure` untuk partitioned + `RECOVER PARTITIONS`), lalu drop temp. Kalau target ACID → konversi dulu.

  - `append` + tabel belum ada → `_handle_ctas_append_new` (CTAS langsung).

- Schema infer saat target belum ada: `_infer_schema_from_query()` - probe `LIMIT 0` untuk nama kolom, lalu `_extract_source_tables()` (regex `FROM|JOIN db.table`) + `_build_merged_schema()` untuk tipe per kolom; kolom alias/computed yang tidak ditemukan → `None` (tanpa CAST).

- Helper `_ctas()` / `_ctas_with_partition()`: selalu set opsi UTF-8 dulu, probe `LIMIT 0`, lalu susun CTAS:


  ```sql

  SET parquet_annotate_strings_utf8=true;

  CREATE TABLE ... STORED AS PARQUET

  TBLPROPERTIES ('transactional'='false')

  AS SELECT ...

  ```


  `match_target_order=True` → CAST sesuai `target_schema` dan isi kolom hilang dengan NULL; partisi selalu diletakkan terakhir di SELECT clause.


#### 5.6.5 Handler write: `_handle_create` / `_handle_append` / `_handle_overwrite`


- **`_handle_create`** (3 step): cek tabel (harus belum ada → kalau ada, `RuntimeError` sarankan append/overwrite) → `_create_table()` (DDL dari `build_create_table_sql`) → `_write_parquet_to_hdfs()`.

- **`_handle_append`** (3-4+ step, dinamis):

  - Terima `pre_scan` dari `_pre_scan_append` (kalau `None`, fallback cek existence live).

  - Kalau tabel existing partitioned: user **wajib** menyuplai `partition_by` yang **sama persis** (case-insensitive) - kalau tidak, `ValueError`.

  - Tabel belum ada → auto-create → write (3 step).

  - Tabel ada → terapkan diff schema sesuai skenario ([6.3](#63-schema-diff-saat-append-3-skenario)): tidak ada diff → step "Schema check" saja; hanya kolom data → `_apply_alter_data_cols`; hanya kolom partition → `_apply_alter_part_cols` (partition migration); keduanya → dua step.

  - Tabel ACID → step konversi `_convert_acid_to_nonacid`.

  - Terakhir write Parquet + `_invalidate_cache`.

- **`_handle_overwrite`** (4 step): cek existence → drop (kalau ada) → create → write. **Selalu rebuild schema dari DataFrame** - tidak ada auto_alter di sini.


#### 5.6.6 Auto-alter: `_apply_alter_data_cols` & `_apply_alter_part_cols`


- **Kolom data baru** → `ALTER TABLE ... ADD COLUMNS (...)` + `INVALIDATE METADATA` + invalidasi cache. Baris lama otomatis NULL untuk kolom baru.

- **Kolom partition baru** → Impala **tidak bisa** `ALTER` kolom partition secara langsung. Strategi **partition migration**:

  1. `build_partition_migration_ctas_sql` → CTAS ke tabel `__migrate_{tbl}_{ts}` dengan schema partition baru; baris lama dapat `CAST(NULL AS tipe)` untuk kolom partition baru.

  2. Drop tabel asli.

  3. Rename tabel migrasi → nama asli.

  4. `INVALIDATE METADATA` + invalidasi cache.

  5. Gagal di tengah → `_safe_drop` tabel migrasi + re-raise (tabel asli masih utuh sebelum step 2).

  - OOM (`Memory limit exceeded`) → pesan error khusus dengan saran export dulu.


#### 5.6.7 Konversi ACID: `_is_acid_table` & `_convert_acid_to_nonacid`


- `_is_acid_table()`: baca `DESCRIBE FORMATTED`, cari baris `transactional = true`.

- `_convert_acid_to_nonacid()`: CTAS ke `__migrate_...` dengan `TBLPROPERTIES ('transactional'='false')` (kolom non-partition dulu, partition terakhir) → drop asli → rename → invalidasi. **Kalau drop berhasil tapi langkah berikutnya gagal**, raise `RuntimeError` berisi instruksi recovery manual (`ALTER TABLE <migrate> RENAME TO <asli>`) data tidak hilang.


#### 5.6.8 Public: `upsert()`


- `_validate_inputs` + `_validate_key_columns` (key tidak boleh kosong/harus ada di df).

- Coerce timestamp partition cols.

- **Pre-scan**: cache hit → 0 SQL round trip; cache miss → satu cursor untuk cek existence + ambil schema.

- `_check_schema_compatibility()` - skenario A/B/C ([6.3](#63-schema-diff-saat-append-3-skenario)). `auto_alter=False` + ada kolom baru → `ValueError`.

- Hitung step: tabel baru = 3; partitioned = 3 + alter steps; non-partitioned = 5 + alter steps.

- Tabel belum ada → `_handle_upsert_fallback_create` (fallback ke create biasa).

- Tabel ada → `_run_upsert()`:

  - **Non-partitioned**: full rewrite via **LEFT JOIN CTAS**:

    1. (opsional) ALTER/migrasi schema.

    2. Tulis data masuk ke **staging table** `__staging_{tbl}_{ts}` (non-partitioned).

    3. `build_left_join_merge_sql` → CTAS ke `__new_{tbl}_{ts}`: `(baris target yang key-nya TIDAK match staging) UNION ALL`. Pilih LEFT JOIN + hash join, bukan `NOT IN` (lebih cepat di Impala).

    4. Drop tabel lama → rename `__new_...` → nama asli → `INVALIDATE METADATA` → invalidasi cache.

    5. `finally`: drop staging table (selalu, sukses maupun gagal).

    6. Gagal → `_safe_drop(new_table)` + `RuntimeError` berisi step terakhir.

  - **Partitioned**: **INSERT OVERWRITE per partition terdampak**:

    1. (opsional) ALTER/migrasi schema.

    2. Tulis ke staging (non-partitioned).

    3. `SELECT DISTINCT <partition cols> FROM staging` → daftar kombinasi partition yang terdampak.

    4. Per kombinasi: `build_insert_overwrite_sql` → `INSERT OVERWRITE target PARTITION (...) SELECT UNION ALL`. **Partition yang tidak tersentuh tidak dibaca/ditulis sama sekali.**

    5. `finally`: drop staging.


#### 5.6.9 Public: `delete()`


- Validasi: `partition` XOR `where_sql` (keduanya None / keduanya diisi → `ValueError`).

- Tabel harus ada (`RuntimeError` kalau tidak ada).

- **`partition` diisi**:

  - Tabel non-partitioned → `ValueError` (sarankan where_sql).

  - `_handle_delete_partition`: validasi nama kolom partition; untuk **partition BOOLEAN** ada jalur khusus - bangun path HDFS manual (`_build_partition_hdfs_path`) lalu `hdfs dfs -rm -r -skipTrash` ( `_hdfs_rm_partition`) → `INVALIDATE METADATA` → baru `DROP IF EXISTS PARTITION` (Impala bermasalah drop partition boolean via SQL saja). Non-boolean: langsung `build_drop_partition_sql` per partisi → `INVALIDATE METADATA` → (opsional) `REFRESH`.

- **`where_sql` diisi**:

  - Tabel partitioned → `NotImplementedError` dengan pesan sarankan `partition=`.

  - `_handle_delete_ctas`: karena Impala tidak punya DELETE row-level efisien → **full rewrite**:

    1. CTAS `__delete_{tbl}_{ts}` = `SELECT ... FROM asli WHERE NOT (where_sql)`.

    2. Drop tabel asli.

    3. Rename `__delete_...` → nama asli + invalidasi cache/metadata.

    4. Kalau gagal **setelah drop** → `RuntimeError` dengan instruksi recovery (`ALTER TABLE __delete_... RENAME TO ...`).

    5. OOM → pesan khusus (tabel terlalu lebar untuk rewrite penuh; sarankan partition delete).


#### 5.6.10 Write Parquet ke HDFS


`_write_parquet_to_hdfs(cursor, df, table_name, refresh, partition_by)`:


- df kosong → return 0.

- Lokasi tabel dari `DESCRIBE FORMATTED` → `resolve_hdfs_path()`.

- Dispatch ke 4 varian penulis:


| Varian | Input | Partitioned |

|---|---|---|

| `_write_subprocess` | pandas | tidak |

| `_write_subprocess_pl` | polars | tidak |

| `_write_subprocess_partitioned` | pandas | ya |

| `_write_subprocess_partitioned_pl` | polars | ya |


Algoritma core (non-partitioned):


1. Ambil `data_cols` schema tabel (cache-aware) → `_build_pyarrow_schema(df, data_cols)` - **schema tabel menang**; kalau tipe target `STRING` tapi dtype sebenarnya bukan string, pakai tipe inferensi (memperluas string→tipe lain). Kolom baru di df ditambahkan di akhir dengan tipe inferensi.

2. `df.reindex(columns=ordered_cols)` - paksa urutan kolom sama dengan schema.

3. `pa.Table.from_pandas(df, schema=pa_schema, preserve_index=False)` (polars: `df.to_arrow().cast(pa_schema)`).

4. **Estimasi ukuran**: tulis sample 500 baris pertama ke buffer → `bytes_per_row` → `rows_per_file = 256MB / bytes_per_row` → `n_files = ceil(total_rows / rows_per_file)`.

5. Tulis chunk ke `tempfile.mkdtemp(prefix="pyla_stage_...")` sebagai `pyla_{ts}_{i:04d}.parquet` (parquet v1.0, **snappy**).

6. **Satu perintah** `hdfs dfs -put -f <semua file> <location>` (batch, bukan per file).

7. `finally`: `shutil.rmtree(stage_dir)`.

8. Partitioned: setelah write → `ALTER TABLE ... RECOVER PARTITIONS`; lalu (opsional) `REFRESH`.


Varian **partitioned (pandas)** (`_write_subprocess_partitioned`):


- `_validate_partition_not_null` dulu (partition tidak boleh NULL).

- Grup baris per kombinasi partition: 1 kolom partition → `dictionary_encode()` Arrow (efisien); multi-kolom → `drop_duplicates()` via pandas.

- Path folder lokal `col=val/...` - boolean jadi `true`/`false`; nilai null → `__HIVE_DEFAULT_PARTITION__` (konvensi Hive).

- Filter Arrow table per grup (`pa.compute.equal` + `and_`), tulis file per grup per chunk 256MB, lalu `hdfs dfs -put -f` seluruh tree staging sekaligus.


Varian **partitioned (polars)** (`_write_subprocess_partitioned_pl`): `df.group_by(partition_by, maintain_order=True)` → per grup `hdfs dfs -mkdir -p` path partisi → drop kolom partition → delegasi ke `_write_subprocess_pl`. (Catatan: varian ini melakukan mkdir+put per grup - lebih banyak subprocess call dibanding varian pandas.)


#### 5.6.11 Helper HDFS


Semua via `subprocess.run(["hdfs", "dfs", ...])` dengan `capture_output=True`:


- `_hdfs_list_files(path)` - `ls -R`, skip `_SUCCESS` & `.crc`.

- `_hdfs_cp_files(src_files, target)` - copy file-flat dengan rename `pyla_{ts}_{i}.ext`.

- `_hdfs_cp_with_structure(src, target)` - copy dengan **mempertahankan subfolder partisi** (`year=2024/month=1/...`), parse output `ls -R` dengan regex 8-field.

- `_hdfs_put(local, dest)`, `_hdfs_mkdir(path)` (`-mkdir -p`).

- `_get_table_location(cursor, table)` - `DESCRIBE FORMATTED`, cari baris `Location:` → `resolve_hdfs_path()`.

- `_parse_db_table_from_hdfs(path)` - reconstruksi `db.table` dari path HDFS (buang namespace, segmen `=`/berakhiran `.db`).


#### 5.6.12 Helper DDL & validasi


- `_table_exists()` - `SHOW TABLES IN db LIKE 'table'`.

- `_create_table()` - `build_create_table_sql(table, df, partition_by)`.

- `_drop_table()` / `_safe_drop()` (drop + invalidasi cache; safe = ignore error) / `_invalidate_metadata()` (ignore error).

- `_validate_inputs()` - cek tipe df (pandas/polars), tidak kosong, nama tabel, mode valid, kolom partition ada di df.

- `_coerce_timestamp_partition_cols()` (+ varian `_pl`) - lihat [5.6.3](#563-public-write-baris-221); mendeteksi `datetime64` ATAU string yang cocok `_DT_LIKE_STR_RE`, format `%Y-%m-%d %H:%M:%S` lalu ganti `:` → `%3A`.

- `_validate_key_columns()` - key_columns upsert tidak kosong & ada di df.


### 5.7 `core/dataframe.py`


Wrapper lazy di sekitar hasil query Impala. Tiga kelas:


#### `LazyPandasResult`


Dikembalikan `ImpylaDataFrame.to_pandas()` untuk query tipe `select`. **Query belum jalan.** Eksekusi tertunda sampai:


- Method modifier dipanggil: `limit(n)`, `head(n=5)`, `tail(n=5, order_by=WAJIB)`, `sample(n=10)` - masing-masing membangun SQL subquery lewat `query_builder` (`build_limit_subquery_sql` dll.) lalu eksekusi → `ImpylaPandasFrame`.

- Atribut DataFrame diakses (`__getattr__`, `__len__`, `__iter__`, `__getitem__`, dst.) → `_get_df()` menjalankan query penuh dan cache hasilnya.


`sample()` khusus: jalankan `COUNT(*)` dulu untuk menghitung persentase `TABLESAMPLE SYSTEM(x%)`, lalu `ORDER BY RAND() LIMIT n`.


#### `LazyPolarsResult`


Versi polars dari di atas; identik perilakunya, return `pl.DataFrame`.


#### `ImpylaDataFrame`


Dibuat oleh `session.sql()`. Menyimpan `cursor`, `table_manager`, `query`.


- **`to_pandas(max_columns=_NOTSET, max_rows=_NOTSET, float_format=_NOTSET, convert_dtypes=False)`**:

  - `detect_query_type(query)`:

    - **`direct`** (SHOW/DESCRIBE/INSERT/DDL/dll.): eksekusi langsung → ambil kolom dari `cursor.description` → `_execute_to_df()` → return `ImpylaPandasFrame` langsung.

    - **`select`** (SELECT/WITH): probe `SELECT * FROM (query) __schema_only LIMIT 0` hanya untuk dapat nama kolom → return `LazyPandasResult`.

  - `display_opts` (max_columns/max_rows/float_format) disimpan ke `ImpylaPandasFrame._display_opts` - hanya berpengaruh saat render).

  - Error `Memory limit exceeded` → `RuntimeError` dengan pesan saran (kurangi kolom / pakai `.to_parquet(col_chunk_size=...)`).

- **`to_polars()`**: sama seperti to_pandas tapi polars; `direct` → `pl.DataFrame`; `select` → `LazyPolarsResult`.

- **`to_parquet(output_path, show_progress, col_chunk_size, key_col, max_ctas_workers=3, row_group_size=1_000_000, skip_safety_check=False)`**: delegasi penuh ke `DataExporter.to_parquet()`).

- **`write(table_name, mode="append", partition_by, refresh, show_progress)`**: tutup cursor dulu, lalu `TableManager.write_from_query()` - jalur CTAS). Docstring menyebut `partition_by` "not supported" padahal kodenya tetap meneruskan - inconsistency kecil.

- **`exec()`**: jalankan query tanpa fetch (untuk DDL/DML tanpa result set). ⚠️ **Punya bug** - mereferensi `self._suppress_transport_warn` yang tidak pernah di-set di `__init__` → `AttributeError` kalau kena `TTransportException`.


### 5.8 `core/data_exporter.py`


Mesin export: `to_pandas`, `to_polars`, `to_parquet`.


- **`iter_cursor_chunks(cursor, columns, rows_per_file)`** (module-level): generator `fetchmany()` → DataFrame chunk. **Saat ini hanya dipakai test** - tidak ada callers di kode library (sisa desain lama sebelum v0.1.38).

- **`_extract_db_table(query)`**: regex `FROM db.table` pertama → `(db, tbl)`. Dipakai `to_parquet` untuk safety check & deteksi partition.


#### `to_pandas` path: `_execute_to_df`


1. `cursor.execute(final_sql)` + `cursor.fetchall()` - **semua baris ke RAM** (OOM risk untuk hasil besar; pesan error khusus bila `Memory limit exceeded`).

2. `build_impala_to_pandas_dtype_map(cursor.description)` → mapping tipe.

3. Bangun `ImpylaPandasFrame(rows, columns)` + set `_display_opts`.

4. `convert_dtypes=True` → `_apply_dtypes()`: cast per kolom sesuai mapping (nullable Int8/16/36..., float64 dari object, dst.); gagal cast → **warning + kolom dibiarkan object** (tidak raise - fallback v0.1.30).

5. `_restore_timestamp_cols()`: deteksi kolom object berisi pola `YYYY-MM-DD HH%3AMM%3ASS` → `unquote` → `pd.to_datetime`.


#### `to_polars` path: `_execute_to_polars_df` + `_build_polars_df`


- Sama, tapi hasil `pl.DataFrame`. Kolom **DECIMAL** spesial: nilai `Decimal` Python → string dengan scale yang benar → `str.to_decimal().cast(pl.Decimal(p,s))`; polars lama tanpa `pl.Decimal` → tetap string. Fallback cast berjenjang (bulk → per-kolom) supaya satu kolom gagal tidak membatalkan yang lain.

- `_restore_timestamp_cols_polars()`: varian polars dari decode timestamp.


#### `to_parquet`


```

to_parquet(query, conn_manager, output_path, show_progress,

           col_chunk_size, key_col, max_ctas_workers, row_group_size,

           skip_safety_check)

```


1. `_extract_db_table(query)` - wajib ada pola `db.table` setelah `FROM`, kalau tidak `ValueError`.

2. **Safety check** (`_check_query_safety`, kecuali `skip_safety_check=True`):

   - Query luar harus punya `WHERE` (subquery di-strip dulu via `_strip_subqueries` yang menghapus konten dalam kurung). Tanpa WHERE → `ValueError` dengan pesan berbeda untuk tabel partitioned vs non; solusi: tambah WHERE atau `skip_safety_check=True`.

   - Kalau kolom partition dipakai `IN (a, b, ...)` dengan >1 nilai → hitung folder & file parquet yang cocok di HDFS (`_count_hdfs_partition_files`, folder name di-`unquote` dulu) → **print warning** (export tetap jalan).

3. **Mode single** (`col_chunk_size=None`) → `_to_parquet_single`:

   - Tabel temp `dpa.__export_{timestamp}` (⚠️ DB `dpa` hardcoded).

   - Probe kolom (`LIMIT 0`); deteksi kolom partition via `_get_partition_cols` (`SHOW PARTITIONS`).

   - Kalau partitioned: pakai **shadow column** - `SELECT ..., col AS __pyla_col ...` lalu `PARTITIONED BY (__pyla_col)`. Artinya: kolom partition **tetap tertulis di dalam file parquet** sebagai kolom data biasa, sekaligus struktur folder partisi tercipta → setelah `hdfs dfs -get` tidak ada post-processing.

   - `hdfs dfs -get <location> <output_path>` → rename folder hasil ke `output_path/<tbl>` → hapus `_impala_insert_staging` → (non-partitioned: flatten subfolder) → kembalikan list file `.parq/.parquet`.

   - `finally`: `DROP TABLE IF EXISTS` temp (gagal drop → `RuntimeError` warning).

4. **Mode column-chunked** (`col_chunk_size=N`, wide table 300+ kolom) → `_to_parquet_col_chunked`:

   - `key_col` **wajib** (str atau list) - dipakai `ORDER BY` di tiap CTAS chunk agar urutan baris antar chunk konsisten (Impala tidak menjamin urutan tanpa ORDER BY).

   - `_build_col_groups()`: pecah kolom jadi grup ≤ N kolom; **key cols non-partition di-prepend** ke semua grup; **kolom partition ikut di semua grup** + `pyla_aliases` (`col AS __pyla_col`).

   - `ThreadPoolExecutor(max_workers=max_ctas_workers)` → per grup `_ctas_download_worker`:

     - **ConnectionManager baru per thread** (`ConnectionManager()`) - sengaja, karena satu transport Thrift tidak thread-safe; worker tidak boleh rebutan cursor session utama.

     - CTAS: `SELECT <grup kolom> FROM (SELECT <grup> FROM (query) ORDER BY key_cols) __ordered` → temp `dpa.__export_{ts}_c{idx}`.

     - `hdfs dfs -get` → pindahkan file ke folder `__chunk_{idx}_{ts}`.

     - `finally`: drop temp + tutup koneksi worker.

   - Semua chunk selesai → `_merge_col_chunks_streaming`:

     - Per partisi (kalau partitioned) atau flat: concat file tiap chunk → `__concat.parquet` (row group `row_group_size`).

     - **Merge posisional per row-group index**: jumlah row group antar chunk harus sama (`RuntimeError` bila beda - "pastikan key_col menghasilkan stable sort").

     - `_horizontal_merge()`: gabungkan kolom secara horizontal (append kolom unik, lalu `select` sesuai urutan `all_cols`; kolom shadow `__pyla_` otomatis terbuang karena tidak ada di `all_cols`).

     - Tulis hasil `pyla_{ts}_{rg:04d}.parq` (snappy); `gc.collect()` tiap iterasi untuk bound RAM.

   - `finally`: hapus semua folder `__chunk_*`.

   - Peak RAM lokal dibatasi (~500 MB untuk concat+merge) karena merge dilakukan row-group demi row-group.


### 5.9 `core/table_inspector.py`


Diakses via `session.inspect(table)`.


- **`_get_full_schema(cursor)`**: `DESCRIBE` + `SHOW PARTITIONS` (kolom sebelum marker `#` = kolom partition) → `(data_cols, part_cols)` sebagai list `(name, TYPE)`.

- **`count()`** → `SELECT COUNT(*)`.

- **`columns()`** → DataFrame `[column_name, data_type, is_partition]`.

- **`info()`** → `InfoResult` (3 query: DESCRIBE, DESCRIBE FORMATTED untuk storage format & location, COUNT). `InfoResult` punya `.meta` & `.schema` (pd.DataFrame), `_repr_html_()` untuk Jupyter, `__repr__` teks untuk terminal.

- **`head(n, columns)` / `tail(n, order_by, columns)` / `sample(n, columns)`**: preview; `tail` wajib `order_by`; `sample` = COUNT dulu → `TABLESAMPLE SYSTEM(pct)` → `ORDER BY RAND() LIMIT n`. Parameter `columns` berguna untuk hindari OOM di tabel lebar.

- **`describe(col_chunk_size=50)`**: statistik ala `pandas.describe()` (count, null_count, null_pct, mean, std, min, max) - dijalankan **per batch 50 kolom** (satu query agregat lebar per batch) lalu digabung horizontal, supaya tidak OOM di tabel lebar. Mean/std hanya untuk tipe numerik.

- **`duplicate_check(key_columns)`**: `GROUP BY keys HAVING COUNT(*) > 1 ORDER BY duplicate_count DESC`.


### 5.10 `batch/batch_inserter.py`


Bulk insert dari folder berisi file Parquet lokal. **Pipeline producer-consumer.**


- Dibuat oleh `session.bulk_insert(target_table, mode, batch_size, refresh, show_progress, safety_memory_factor=0.7, auto_alter=True)` → return objek ini (method chaining).

- **`process(fn)`**: daftar transformasi `df` yang dijalankan per batch (method chaining juga).

- **`from_parquet(directory, pattern=None)`**:

  1. Cari file `*.parq` + `*.parquet` (rglob, sorted; `pattern` opsional).

  2. `batch_size` = argumen user, atau auto via `advise_batch_size()`.

  3. **Chunk pertama** → `session.write(df, ..., refresh=False, show_progress=False, auto_alter=...)` - **satu-satunya chunk yang lewat schema check**; sekalian dapat `hdfs_location` tabel target. Lalu start `num_upload_workers` (default 3) consumer thread.

  4. **Chunk ke-2 dst.**: `df.to_parquet(tmp)` lokal → masukkan ke `queue.Queue(maxsize=8)` (backpressure).

  5. **`_consumer`** (worker thread): ambil dari queue → `hdfs dfs -put` → hapus file temp. Error → simpan ke list `errors` + set `cancel` event (semua worker berhenti bersih).

  6. `finally`: kirim sentinel per worker + join.

  7. Ada error → raise error pertama. `refresh=True` → `session.refresh()` **sekali** di akhir.

- Catatan: akses `self._session._table_manager` (private antar objek) - coupling yang sengaja diterima agar tidak Duplikasi logika.


### 5.11 `utils/query_builder.py`


**Semua SQL dirakit di sini** sebagai pure function (mudah di-test tanpa koneksi).


- **Mapping dtype**:

  - `PANDAS_TO_IMPALA_TYPE` / `POLARS_TO_IMPALA_TYPE`: dict dtype → tipe Impala. Catatan: unsigned int di-upcast (uint8→SMALLINT dll.), `object`/`binary`/`category` → STRING, `timedelta64` → STRING.

  - `map_dtype(dtype, series=None)`: fungsi inti. Special: kolom `object` yang isinya `Decimal` → **auto-detect `DECIMAL(precision, scale)`** dengan sampling maks 10.000 nilai (`random_state=42`), precision di-cap 38. polars `Decimal` → `DECIMAL(p,s)` langsung. datetime → TIMESTAMP. Fallback → STRING.

- **Nama tabel**: `parse_table_name("db.tbl")`; generator nama temp bertimestamp: `build_staging_table_name` (`__staging_...`), `build_new_table_name` (`__new_...`), `build_migration_table_name` (`__migrate_...`), `build_delete_table_name` (`__delete_...`).

- **DDL**: `build_create_table_sql` (CREATE TABLE IF NOT EXISTS, kolom dari `map_dtype`, opsional PARTITIONED BY, `STORED AS PARQUET`, `TBLPROPERTIES ('transactional'='false')`), `build_drop_table_sql`, `build_check_table_exists_sql` (SHOW TABLES IN ... LIKE), `build_invalidate_metadata_sql`, `build_rename_table_sql`, `build_alter_add_columns_sql`.

- **Migration**: `build_partition_migration_ctas_sql` ([5.6.6](#566-auto-alter-_apply_alter_data_cols--_apply_alter_part_cols)).

- **Merge upsert**: `build_left_join_merge_sql`); `build_ctas_merge_sql` (varian `NOT IN` lama - **sudah tidak dipakai kode library**, hanya tersisa di test & export).

- **Upsert partitioned**: `build_get_distinct_partitions_sql`, `build_insert_overwrite_sql` (LEFT JOIN per partisi + filter partition di kedua sisi).

- **Inspector**: `build_count_sql`, `build_head_sql`, `build_tail_sql` (ORDER BY DESC LIMIT n lalu ASC), `build_sample_sql` (TABLESAMPLE + RAND), `build_describe_sql` (satu query agregat lebar: per kolom 6 ekspresi count/null/avg/stddev/min/max), `build_duplicate_check_sql`.

- **Delete**: `build_drop_partition_sql` (`ALTER TABLE DROP IF EXISTS PARTITION`; nilai BOOLEAN diformat `true`/`false` tanpa kutip lewat `_fmt_partition_val_for_sql`), `build_delete_ctas_sql` (`WHERE NOT (cond)`).

- **Subquery untuk to_pandas**: `_apply_limit` (injeksi LIMIT langsung, mengganti LIMIT lama di ujung query - sejak v0.1.29 tidak pakai wrapper subquery), `build_count/limit/head/tail/sample_subquery_sql`. `build_sample_subquery_sql` menyuntikkan `TABLESAMPLE SYSTEM(pct)` ke referensi `FROM` **pertama** via regex - getar untuk query kompleks (lihat [9](#9-pitfalls-untuk-developer)).

- Helper format nilai partition: `_fmt_partition_val` (label), `_fmt_partition_val_for_sql` (SQL literal), `_fmt_partition_filter` (kondisi WHERE; boolean → `True`/`False` tanpa kutip).


### 5.12 `utils/progress.py`


Semua tampilan progres (banner, step `[ OK ]`, elapsed time, summary) dengan ANSI color.


- **`OperationContext`** (dataclass): metadata operasi (operation, table_name, total_rows, mode, key_columns, partition_by, source, start_time).

- **`_NoOpProgress`** (null object): semua method no-op - dipakai saat `show_progress=False` agar call-site tidak perlu `if`.

- **`ProgressManager`**: write/upsert - `start_operation/complete_operation/fail_operation`, `start_step/complete_step/fail_step` dengan counter `n / total`.

- **`StreamProgressManager`**: header/chunk/summary untuk streaming - **tidak dipakai kode library saat ini**.

- **`ExportProgressManager`**: header export, `print_col_chunk_plan`, `print_step`, summary.

- **`BulkInsertProgressManager`**: header bulk insert, per-chunk line, summary.

- **`DeleteProgressManager`**: `print_header_partition` vs `print_header_ctas`, step, summary.


### 5.13 `utils/memory.py`


Memory advisor container-aware:


- **`get_available_ram()`**: baca cgroup **v2** (`/sys/fs/cgroup/memory.max` − `memory.current`), fallback cgroup **v1** (`memory.limit_in_bytes` − `memory.usage_in_bytes`, sentinel `2^63-4096` = tanpa limit), fallback terakhir `psutil.virtual_memory().available`.

- **`_raw_fetch_bytes_per_row(df)`**: estimasi ukuran per baris sebagai **tuple Python mentah** (hasil `fetchmany`): int 28B, float 24B, bool 28B, datetime 56B, string = deep size ×1.2, + 8B pointer per kolom, + 64B overhead tuple/list per baris.

- **`advise_rows_per_file(sample_df, safety_factor=0.7, min_rows=100k, max_rows=80M, verbose)`**: peak per baris = raw tuple + DataFrame; budget = RAM × safety; hasil dibulatkan ke 100k, clamp `[min, max]`; cetak laporan bila verbose. ⚠️ Docstring menyebut max 10 juta tapi kode 80 juta.


### 5.14 `utils/parquet.py`


Helper Parquet untuk bulk path:


- **`classify_schema(schema)`**: klasifikasi kolom Arrow → `{binary, decimal_int, decimal_flt}` (decimal scale 0 = int).

- **`batch_to_df(batch, col_groups)`**: konversi `RecordBatch` → pandas; kolom binary → string, decimal_int → int64, decimal_flt → float64 (penyederhanaan tipe sebelum masuk pipeline); `to_pandas(self_destruct=True, split_blocks=True, types_mapper=...)` - mapper menjaga int menjadi **nullable Int8/32/64** pandas (bukan float64).

- **`advise_batch_size(first_file, safety_factor, sample_rows=500, verbose)`**: sample file pertama → `advise_rows_per_file`.

- **`prepare_polars_df(df)`**: cast `Binary`→String, `Decimal`→Float64 sebelum konversi Arrow.

- **`iter_polars_batches(file, batch_size)`**: baca Parquet via `pl.scan_parquet().slice().collect()` per batch → Arrow → pandas. Rantai ini memperbaiki masalah int32 nullable (Polars→Arrow mempertahankan null bitmap dengan benar).

- **`advise_batch_size_polars(...)`**: varian advisor dari sample polars.


### 5.15 `utils/type_mappings.py`


Mapping **Impala → pandas/polars** (arah balik dari query_builder):


- `IMPALA_TO_PANDAS_DTYPE`: tinyint→`Int8` ... bigint→`Int64`, float→float32, double→float64, boolean→boolean. (Nullable pandas dtype untuk integer - penting agar NULL tidak jadi float.)

- `IMPALA_TO_POLARS_DTYPE`: serupa + string/varchar.

- `build_impala_to_pandas_dtype_map(cursor_description)`: dari deskripsi cursor impyla (kolom[1] = nama tipe).

- `build_impala_to_polars_dtype_map(...)`: return `{col: (pl.DataType, is_decimal)}`; DECIMAL diambil precision/scale dari kolom[4]/kolom[5] deskripsi cursor; fallback `pl.String` bila polars tidak punya `pl.Decimal` (`_HAS_POLARS_DECIMAL`).


### 5.16 `utils/dataframe_option.py`


- **`_NOTSET = object()`**: sentinel "parameter tidak diberikan" (untuk bedakan `None` yang sah vs tidak diisi) - dipakai `to_pandas(max_columns=_NOTSET, ...)`.

- **`ImpylaPandasFrame(pd.DataFrame)`**: subclass dengan `_metadata = ["_display_opts"]` (display options ikut terbawa operasi DataFrame).

  - `__repr__` / `_repr_html_` menerapkan `pd.option_context(display.max_columns, display.max_rows, display.float_format, ...)` **hanya saat render** - tidak mengubah state global pandas, tidak mempengaruhi DataFrame lain.

  - `_to_even()`: angka ganjil dibulatkan naik (+1) karena pandas menampilkan `val//2` atas + `val//2` bawah.


### 5.17 `utils/load_parquet.py`


`load_parquet(input_path)`:


- rglob `*.parq` + `*.parquet` (sorted); kosong → DataFrame kosong.

- `advise_batch_size_polars(file_pertama, safety_factor=0.8)` → baca semua file per batch via `iter_polars_batches` → `pd.concat(ignore_index=True)`.

- Diekspor sebagai API publik (`from lisa.utility import pyla; pyla.load_parquet(...)`).


### 5.18 `utils/query_type.py`


`detect_query_type(query)`: kata kunci pertama `SELECT`/`WITH` → `select` (boleh scan besar → jalur lazy + schema probe); lainnya (`SHOW`, `DESCRIBE`, `INSERT`, `CREATE`, `ALTER`, `DROP`, ...) → `direct` (eksekusi langsung). Query kosong/tanpa kata kunci → `select`.


### 5.19 `utils/hdfs.py`


- **`_get_default_fs()`** (`lru_cache(1)`): env **`PYLA_DEFAULT_HDFS`** bila ada (di-normalisasi jadi `hdfs://...`), kalau tidak `hdfs getconf -confKey fs.defaultFS`.

- **`resolve_hdfs_path(location)`**: buang namespace lama dari `location`, tempel namespace default saat ini → path HDFS penuh. **Selalu rewrite namespace** - dipakai setiap resolve `Location:` dari `DESCRIBE FORMATTED`, agar portable antar cluster/namespaces.


### 5.20 `utils/__init__.py`


Re-export hampir semua fungsi utils (query builder, progress, memory, parquet, type mapping, hdfs, query_type, load_parquet, `ImpylaPandasFrame`, `_NOTSET`). Catatan: baris 23 tertulis `from.type_mappings import (...)` - tanpa spasi; secara Python ini **valid** (setara `from .type_mappings import ...`) tapi membingungkan.


### 5.21 `experiment/` - integration test


- **`integration_test.py`**: tes end-to-end ke **cluster live** (butuh Kerberos + env `PYLA_IMPALA_HOSTNAME`). Pakai DB `dpa`, prefix tabel `arg_test_`, helper `_banner/_result`, counter PASS/FAIL manual. Mencakup write (semua mode), upsert, delete, sql export, bulk.


### 5.22 `tests/` - 17 file unit test


- Framework: **`unittest` + `unittest.mock`** (`MagicMock`, `patch`). **Tidak butuh cluster** - `ConnectionManager`, cursor, dan subprocess di-mock semua.

- Terbesar: `test_table_manager.py`, `test_data_exporter.py` (1.897), `test_query_builder.py` (1.344).

- Coverage per modul hampir lengkap: session, connection, configs, dataframe, exporter, inspector, batch inserter, semua utils.

- Cara jalankan: lihat [7.4](#74-menjalankan-unit-test).


### 5.23 File pendukung root


- **`pyproject.toml`**: package `lisa` v0.1.40; `readme = "pyla/README.md"`; dependencies: `pandas>=1.3.5,<=1.5.3`, `impyla>=0.18.0,<=0.24.0`, `pyarrow>=12.0.1,<=25.0.0`, `psutil>=5.9.0,<=5.9.5`, `polars>=0.18.4,<=1.43.0`; `requires-python >=3.7`; exclude `development*`/`documentation*`. ⚠️ Path `readme = "pyla/README.md"` tidak ada di repo ini (file aktual: `lisa/utility/pyla/README.md`) - konfirmasi ke tim bagaimana proses build sebenarnya. ⚠️ Nama package di sini (`lisa`, v0.1.40) berbeda dengan nama paket produksi yang dipublikasikan (`dpa-lisa`, v4.0.0) - lihat [2.1](#21-dua-channel-satu-kode).

- **`pipeline.yml`**: pipeline CI/CD internal (gaya Jenkins declarative). Variabel per branch (`DEV1`, `UAT1`, `master`). Compile stage: **SonarQube** quality gate `OverallCode - mira` (hard gate) + coverage. Post: `python -m build` → **twine upload ke Artifactory internal** (BCA). ⚠️ Kredensial upload tertulis plaintext di file ini. ⚠️ Masih referensi `mira` ([2.4](#24-jejak-legacy-mira-di-repo-ini)).

- **`build.sh`**: zip seluruh folder (exclude mengikuti `.gitignore`) → `<nama-folder>.zip`. Ini alat build **channel mira** (zip manual).

- **`changelog.md`**: riwayat 0.1.1 → 0.1.40, format: `versi - tanggal`, bullet `[✅]` fitur / `[❌]` bugfix, daftar file terdampak.

- **`README.md`** (root): pengantar repo + pointer ke `HANDOFF.md` dan `lisa/utility/pyla/README.md` (sudah diisi).

- **`.gitignore`**: `*.zip`, `__pycache__`, `build.sh`, `.codentic`, `dump`, dll.


---


## 6. Flow Utama


### 6.1 Koneksi (lifecycle ConnectionManager)


```dot

digraph {

    rankdir=TD; splines=ortho; nodesep=0.5; ranksep=0.7;

    fontname="DejaVu Sans"; fontsize=9;

    node [fontname="DejaVu Sans", fontsize=9, style=filled, fillcolor="#fafafa", shape=box, margin="0.12,0.06"];

    edge [color="#888", arrowsize=0.7];

    node [shape=diamond, fillcolor="#fffbe6", style=filled];


    A [shape=box, fillcolor="#d6eaff", label="ImpylaSession()"];

    B [shape=box, fillcolor="#fafafa", label="ConnectionManager init"];

    C [shape=box, fillcolor="#fafafa", label="baca PYLA_IMPALA_HOSTNAME"];

    D [shape=box, fillcolor="#fafafa", label="connect (GSSAPI/Kerberos)"];

    E [shape=ellipse, fillcolor="#d6ffd6", label="siap"];

    F [label="get_cursor()?", fontsize=8];

    G [shape=box, fillcolor="#fafafa", label="reconnect proaktif"];

    H [shape=box, fillcolor="#fafafa", label="_RetryingCursor"];

    I [label="koneksi putus?", fontsize=8];

    J [shape=ellipse, fillcolor="#d6ffd6", label="hasil"];

    K [shape=box, fillcolor="#fafafa", label="reconnect"];

    L [label="retry sukses?", fontsize=8];

    M [shape=box, fillcolor="#ffd6d6", label="ImpylaConnectionError"];

    N [label="close?", fontsize=8];

    O [shape=ellipse, fillcolor="#ffe8cc", label="force_close (conn→transport→socket)"];


    A -> B -> C -> D -> E;

    E -> F;

    F -> G [label="idle>60s", fontsize=7];

    F -> H [label="normal", fontsize=7];

    G -> H;

    H -> I;

    I -> J [label="tidak", fontsize=7];

    I -> K [label="ya", fontsize=7];

    K -> L;

    L -> J [label="ya", fontsize=7];

    L -> M [label="tidak", fontsize=7];

    E -> N [style=dashed];

    N -> O [fontsize=7];

}

```


Poin kunci: Koneksi dibuat **eager** saat `ImpylaSession()`, gagal connect = gagal konstruk (bukan saat query pertama). `cursor()` context manager memegang **lock global**,** query antar thread diserialisasi. `suppress_warn=True` (default) meredam log thrift/impala + stderr selama operasi.


### 6.2 `session.write()` - DataFrame → tabel Impala


```dot

digraph {

    rankdir=TD; splines=ortho; nodesep=0.4; ranksep=0.65;

    fontname="DejaVu Sans"; fontsize=9;

    node [fontname="DejaVu Sans", fontsize=9, style=filled, fillcolor="#fafafa", shape=box, margin="0.12,0.06"];

    edge [color="#888", arrowsize=0.7];

    node [shape=diamond, fillcolor="#fffbe6", style=filled];


    S [shape=box, fillcolor="#d6eaff", label="session.write()"];

    V [label="validate + coerce timestamp"];

    M [label="mode?", fontsize=8];

    C1 [label="cek: belum ada?"];

    C2 [label="CREATE TABLE"];

    O1 [label="drop (kalau ada)"];

    O2 [label="CREATE TABLE"];

    P [label="pre-scan schema"];

    PS [label="hasil pre-scan", fontsize=8];

    AC [label="auto CREATE"];

    AD [label="ALTER ADD COLUMNS"];

    AM [label="partition migration"];

    ERR1 [shape=box, fillcolor="#ffd6d6", label="ValueError: kolom hilang"];

    ACID [label="konversi ACID→non-ACID"];

    W [fillcolor="#fffbe6", label="write_parquet_to_hdfs"];

    WS [label="schema PyArrow + sample 500 baris"];

    WF [label="chunk parquet lokal (snappy)"];

    HP [label="hdfs dfs -put"];

    RP [label="RECOVER PARTITIONS + REFRESH"];

    DONE [shape=ellipse, fillcolor="#d6ffd6", label="selesai"];


    S -> V -> M;

    M -> C1 [label="create", fontsize=7];

    M -> O1 [label="overwrite", fontsize=7];

    M -> P [label="append", fontsize=7];

    C1 -> C2;

    O1 -> O2;

    C2 -> W; O2 -> W;

    P -> PS;

    PS -> AC [fontsize=7];

    PS -> AD [fontsize=7];

    PS -> AM [fontsize=7];

    PS -> ERR1 [fontsize=7];

    PS -> ACID [fontsize=7];

    AC -> W; AD -> W; AM -> W; ACID -> W;

    W -> WS -> WF -> HP -> RP -> DONE;

}

```


Detail algoritma pecah file): `bytes_per_row` dari sample 500 baris → `rows_per_file = 256MB / bytes_per_row` → `n_files = ceil(rows / rows_per_file)`.


### 6.3 Schema diff saat append (3 skenario)


Di `_check_schema_compatibility()`:


| Skenario | Kondisi | Perilaku |

|---|---|---|

| **A** | DataFrame punya kolom **lebih banyak** | Kembalikan daftar kolom baru → `ALTER TABLE ADD COLUMNS` (kolom data) atau **partition migration** (kolom partition). Hanya jika `auto_alter=True`; kalau `False` → `ValueError`. |

| **B** | DataFrame **kekurangan** kolom yang ada di tabel | `ValueError` dengan daftar nama kolom yang hilang. **Selalu raise**, apa pun `auto_alter`. |

| **C** | Konflik tipe pada kolom yang sama | ⚠️ **Kode check-nya sedang di-comment out** - padahal docstring masih menjanjikan `ValueError`. |


Perbandingan nama kolom **case-insensitive**; tipe df dipetakan via `map_dtype`.


### 6.4 `session.upsert()`


```dot

digraph {

    rankdir=TD; splines=ortho; nodesep=0.5; ranksep=0.65;

    fontname="DejaVu Sans"; fontsize=9;

    node [fontname="DejaVu Sans", fontsize=9, style=filled, fillcolor="#fafafa", shape=box, margin="0.12,0.06"];

    edge [color="#888", arrowsize=0.7];

    node [shape=diamond, fillcolor="#fffbe6", style=filled];


    U [shape=box, fillcolor="#d6eaff", label="session.upsert()"];

    V [label="validate + coerce + pre-scan"];

    EX [label="tabel ada?", fontsize=8];

    FC [label="CREATE + write biasa"];

    ST [label="tulis ke staging"];

    PT [label="partitioned?", fontsize=8];

    LJ [label="LEFT JOIN CTAS\n(target + staging)"];

    DR [label="drop tabel lama"];

    RN [label="rename staging → asli"];

    DP [label="SELECT DISTINCT partition"];

    IO [label="INSERT OVERWRITE\nper partisi"];

    CL [shape=ellipse, fillcolor="#d6ffd6", label="cleanup staging"];


    U -> V -> EX;

    EX -> FC [label="tidak", fontsize=7];

    EX -> ST [label="ya", fontsize=7];

    ST -> PT;

    PT -> LJ [label="tidak", fontsize=7];

    PT -> DP [label="ya", fontsize=7];

    LJ -> DR -> RN;

    DP -> IO;

    RN -> CL;

    IO -> CL;

}

```


**Non-partitioned** = full table rewrite (LEFT JOIN hash join, sengaja bukan `NOT IN`). **Partitioned** = hanya partition yang key-nya muncul di data masuk yang ditulis ulang. Gagal di tengah → tabel `__new_...`/staging dibersihkan, `RuntimeError` dengan nomor step.


### 6.5 `session.delete()`


**`partition={...}`** (tabel partitioned): `ALTER TABLE ... DROP IF EXISTS PARTITION (...)` per partisi → `INVALIDATE METADATA` → `REFRESH`. Partition **BOOLEAN** khusus: hapus folder HDFS-nya dulu via `hdfs dfs -rm -r -skipTrash` lalu baru DROP PARTITION. **`where_sql="..."`** (tabel non-partitioned): CTAS tabel `__delete_...` dengan `WHERE NOT (kondisi)` → drop asli → rename. Gagal setelah drop → pesan recovery manual. Tabel partitioned → `NotImplementedError` (arahkan ke `partition=`).


### 6.6 `session.sql()` → `to_pandas()` / `to_polars()` (lazy)


```dot

digraph {

    rankdir=TD; splines=ortho; nodesep=0.5; ranksep=0.65;

    fontname="DejaVu Sans"; fontsize=9;

    node [fontname="DejaVu Sans", fontsize=9, style=filled, fillcolor="#fafafa", shape=box, margin="0.12,0.06"];

    edge [color="#888", arrowsize=0.7];

    node [shape=diamond, fillcolor="#fffbe6", style=filled];


    Q [shape=box, fillcolor="#d6eaff", label="session.sql(query)"];

    DF [label="ImpylaDataFrame\n(query belum jalan)"];

    TP [label="to_pandas()"];

    QT [label="query type?", fontsize=8];

    EX [label="eksekusi langsung\n→ ImpylaPandasFrame"];

    PROBE [label="probe LIMIT 0\n→ nama kolom saja"];

    LZ [label="LazyPandasResult"];

    SUB [label="subquery → eksekusi"];

    FULL [shape=ellipse, fillcolor="#d6ffd6", label="eksekusi penuh (cached)"];


    Q -> DF -> TP -> QT;

    QT -> EX [label="direct\n(SHOW/DDL)", fontsize=7];

    QT -> PROBE [label="select", fontsize=7];

    PROBE -> LZ;

    LZ -> SUB [label=".head/.tail/.limit", fontsize=7];

    LZ -> FULL [label="atribut df", fontsize=7];

}

```


Data **tidak di-fetch** sampai benar-benar dibutuhkan, ini inti desain "lazy". `tail()` wajib `order_by`; `sample()` butuh COUNT dulu. Hasil `to_pandas` adalah `ImpylaPandasFrame`, display options (max_columns/max_rows/float_format) hanya saat render.


### 6.7 `to_parquet()` - export ke Parquet lokal


```dot

digraph {

    rankdir=TD; splines=ortho; nodesep=0.5; ranksep=0.65;

    fontname="DejaVu Sans"; fontsize=9;

    node [fontname="DejaVu Sans", fontsize=9, style=filled, fillcolor="#fafafa", shape=box, margin="0.12,0.06"];

    edge [color="#888", arrowsize=0.7];

    node [shape=diamond, fillcolor="#fffbe6", style=filled];


    T [shape=box, fillcolor="#d6eaff", label="to_parquet()"];

    SC [label="safety check: WHERE wajib"];

    CC [label="col_chunk_size?", fontsize=8];

    S1 [label="satu CTAS ke tabel temp"];

    S2 [label="partitioned → shadow column"];

    S3 [label="hdfs dfs -get"];

    K1 [label="key_col wajib"];

    K2 [label="pecah kolom → grup ≤ N\n(3 worker thread)"];

    K3 [label="CTAS per grup\n+ koneksi sendiri per thread"];

    K4 [label="download per grup"];

    K5 [label="merge posisional per row-group"];

    K6 [shape=ellipse, fillcolor="#d6ffd6", label="output .parq + cleanup"];


    T -> SC -> CC;

    CC -> S1 [label="None", fontsize=7];

    CC -> K1 [label="N > 0", fontsize=7];

    S1 -> S2 -> S3;

    K1 -> K2 -> K3 -> K4 -> K5 -> K6;

}

```


**Shadow column `__pyla_`**: kolom partition asli tetap ikut tertulis di dalam file parquet; shadow-nya hanya untuk membentuk struktur folder, tidak ada post-processing setelah download. **Merge posisional** bergantung pada `ORDER BY key_col` yang stabil; row group count antar chunk wajib sama.


### 6.8 `ImpylaDataFrame.write()` - query → tabel (CTAS)


Data **tidak pernah keluar dari Impala**: `create`/`overwrite` = CTAS langsung (overwrite punya guard self-reference); `append` ke tabel existing = CTAS ke `__ctas_temp_...` (kolom dipaksa ikut schema target via CAST/NULL) → **copy file HDFS** temp → lokasi target (dengan struktur partisi bila partitioned + `RECOVER PARTITIONS`) → drop temp; `append` ke tabel ACID → konversi non-ACID dulu.


### 6.9 `bulk_insert()` - producer-consumer


```dot

digraph {

    rankdir=LR; splines=ortho; nodesep=0.5; ranksep=1.2;

    fontname="DejaVu Sans"; fontsize=9;

    node [fontname="DejaVu Sans", fontsize=9, style=filled, fillcolor="#fafafa", shape=box, margin="0.12,0.06"];

    edge [color="#888", arrowsize=0.7];

    node [shape=diamond, fillcolor="#fffbe6", style=filled];


    subgraph cluster_producer {

        label="Main thread"; style=filled; fillcolor="#eef6ff"; fontsize=8;

        R [label="baca parquet", fillcolor="#d6eaff"];

        T [label="terapkan .process(fn)", fillcolor="#d6eaff"];

        C1 [label="chunk 1?", fontsize=8];

        W1 [label="session.write\n+ schema check", fillcolor="#d6eaff"];

        LW [label="df.to_parquet (temp)", fillcolor="#d6eaff"];

    }

    subgraph cluster_consumer {

        label="3 consumer threads"; style=filled; fillcolor="#eeffee"; fontsize=8;

        P1 [label="hdfs dfs -put", fillcolor="#d6ffd6"];

    }

    Q [shape=ellipse, fillcolor="#fffbe6", label="queue (max 8)"];

    RF [shape=ellipse, fillcolor="#d6ffd6", label="REFRESH"];


    R -> T -> C1;

    C1 -> W1 [label="ya", fontsize=7];

    C1 -> LW [label="tidak", fontsize=7];

    W1 -> Q;

    LW -> Q;

    Q -> P1;

    P1 -> RF;

}

```


Schema check **hanya sekali** (chunk 1); chunk berikutnya nol overhead SQL. Error di consumer → `cancel` event → seluruh pipeline berhenti bersih → raise error pertama.


### 6.10 `inspect()`


`session.inspect(table)` → `TableInspector`: `count()` (COUNT), `info()` (DESCRIBE + DESCRIBE FORMATTED + COUNT → `InfoResult`), `columns()`, `head/tail/sample` (preview, bisa pilih kolom), `describe(col_chunk_size=50)` (statistik batched), `duplicate_check(keys)`.


---


## 7. Setup & Cara Develop


### 7.1 Requirements runtime


Library ini dirancang berjalan **di dalam Cloudera Machine Learning (CML)** dengan syarat: **Python ≥ 3.7** (dependency dipin: pandas ≤1.5.3, impyla, pyarrow, psutil, polars); **Kerberos/KDC**, koneksi memakai `GSSAPI` + service name `impala`, di luar CML butuh `kinit` dengan principal yang benar; **Binary `hdfs` di PATH**, semua operasi HDFS memakai subprocess CLI (`hdfs dfs -put/-get/-cp/-rm/-mkdir/-ls`, `hdfs getconf`), tidak ada HDFS client Python.

4. **Env var**:

   - `PYLA_IMPALA_HOSTNAME` (**wajib**) - format `"host:port"` (mis. `impala.example.com:21050`).

   - `PYLA_DEFAULT_HDFS` (opsional) - namespace HDFS default (mis. `ns-bigdata`); tanpa ini memakai `hdfs getconf -confKey fs.defaultFS`.

5. Akses baca/tulis HDFS ke database target, dan hak akses membuat tabel di DB tempat tabel temp dibuat (temp export selalu di DB `dpa`).


### 7.2 Install untuk development (editable)


```bash

cd lisa-pyla-dev

python3 -m venv .venv && source .venv/bin/activate

pip install -e .            # instal package 'lisa' editable + dependencies

# atau minimal dependencies saja untuk menjalankan test:

pip install pandas pyarrow impyla psutil polars pytest

```


> `pip install -e .` memakai `pyproject.toml` (package `lisa`). Setelah itu `from lisa.utility import pyla` tersedia.


### 7.3 Konfigurasi koneksi untuk tes manual


```bash

export PYLA_IMPALA_HOSTNAME="impala-host.example.com:21050"

# opsional:

export PYLA_DEFAULT_HDFS="ns-bigdata"

kinit user@REALM        # bila di luar CML

```


```python

from lisa.utility import pyla

s = pyla.ImpylaSession()          # TANPA env="PROD" - parameter itu deprecated

print(s.inspect("dpa.some_table").info())

s.close()

```


### 7.4 Menjalankan unit test


Unit test **tidak butuh cluster** (semua koneksi di-mock):


```bash

cd lisa-pyla-dev

python3 -m pytest tests/ -v                 # cara prefersk

# atau tanpa pytest:

python3 -m unittest discover -s tests -v

```


17 file; jika ada yang gagal karena environment (mis. versi pandas/polars), bandingkan dulu dengan test yang ada, konvensi test memakai `unittest.mock.patch` pada `ConnectionManager`/`cursor`. Catatan: `tests/` mengimpor via path `lisa.utility.pyla.*`, jadi package harus terinstall (atau root repo di `PYTHONPATH`).


### 7.5 Integration test (butuh cluster)


```bash

export PYLA_IMPALA_HOSTNAME=...

python3 lisa/utility/pyla/experiment/integration_test.py

```


Memakai DB `dpa` dan tabel berprefix `arg_test_`, **jangan jalankan ke production tanpa izin**; baca dulu konstanta `DB`/`TABLE_PREFIX` di file itu. `experiment/test/pyla_unit_test.py` saat ini **tidak bisa jalan** (import `mira`).


### 7.6 Build & rilis


**Channel production (lisa):** User production meng-install via pip dari registry internal: `pip install dpa-lisa==4.0.0` (nama paket `dpa-lisa`; versi terbaru selalu dikonfirmasi ke maintainer). Pastikan semua perubahan masuk `master`, unit test hijau. Rilis **mengikuti siklus library tim `lisa`**, Pyla tidak bisa deploy mandiri ([2.2](#22-kenapa-ada-dua-channel)). Koordinasi dengan maintainer library `lisa`. `pipeline.yml` (bila dipakai): SonarQube gate → `python -m build` → twine upload ke Artifactory internal. ⚠️ Perbaiki dulu kredensial & nama folder `mira` ([2.4](#24-jejak-legacy-mira-di-repo-ini)) sebelum mengandalkan pipeline ini.


**Channel development (mira, zip manual):**

```bash

./build.sh        # menghasilkan lisa-pyla-dev.zip (exclude mengikuti .gitignore)

```

Lalu rename root package `lisa/` → `mira/` sesuai proses distribusi mira yang berlaku (import user menjadi `from mira.utility import pyla`). Kirim zip ke user yang butuh.


### 7.7 Checklist bump versi (JANGAN sampai ada yang kelewat)


Versi tercatat di **dua tempat** dan harus sama: `pyproject.toml` → `version = "x.y.z"`; `lisa/utility/pyla/__init__.py` → `version = "x.y.z"`; tambah entri di `changelog.md` mengikuti format yang ada: `x.y.z - <tanggal>` + bullet `[✅]`/`[❌]` + daftar file terdampak; commit message historis mengikuti gaya: `x.y.z - <tanggal> [✅] ...` (lihat `git log`).


### 7.8 Git


Branch aktif: `master`. Versi dilacak lewat `changelog.md` + commit message.


---


## 8. Referensi Type Mapping


### 8.1 DataFrame/polars → Impala (DDL create)


via `query_builder.map_dtype` (`PANDAS_TO_IMPALA_TYPE`, `POLARS_TO_IMPALA_TYPE`):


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

| object berisi `Decimal` | **DECIMAL(p, s)** auto-detect (sample ≤10k, p ≤ 38) |

| polars Int8..Int64, UInt*, Float*, Boolean, String/Utf8, Binary, Date | TINYINT..BIGINT, FLOAT/DOUBLE, BOOLEAN, STRING, DATE |

| polars Decimal(p,s) | DECIMAL(p,s) |

| **fallback tak dikenal** | STRING |


### 8.2 Impala → pandas (saat fetch query, `convert_dtypes=True`)


| Impala | pandas |

|---|---|

| tinyint / smallint / int / integer / bigint | Int8 / Int16 / Int32 / Int32 / Int64 (nullable) |

| float | float32 |

| double / double precision / real | float64 |

| boolean | boolean |

| lainnya (string, timestamp, decimal, ...) | dibiarkan object / hasil fetch |


### 8.3 Impala → polars


| Impala | polars |

|---|---|

| tinyint..bigint | Int8..Int64 |

| float | Float32 |

| double/real | Float64 |

| boolean | Boolean |

| string / varchar | String (atau Utf8 di polars lama) |

| decimal | Decimal(p,s) - fallback String bila polars tanpa Decimal |


### 8.4 DataFrame → PyArrow (saat tulis Parquet)


Tabel lengkap di `table_manager.py`: `IMPALA_TO_PA`, `PANDAS_TO_PA`, `POLARS_TO_PA`. Aturan utama saat menulis ke tabel existing: tipe **schema tabel menang** (`_impala_type_to_pa`, termasuk `DECIMAL(p,s)` via regex); pengecualian tipe tabel `STRING` tapi dtype sebenarnya non-string → pakai tipe inferensi; kolom baru (tidak ada di tabel) → tipe inferensi dari df; `DECIMAL` pandas ArrowDtype dipertahankan presisinya.


---


## 9. Pitfalls untuk Developer


**Error tertelan:** `suppress_transport_warn` default `True` menelan `TTransportException`, reproduce dengan `ImpylaSession(suppress_transport_warn=False)`. **`env="PROD"` sudah deprecated**; sejak v0.1.39 semua konfigurasi lewat `PYLA_IMPALA_HOSTNAME`. **`to_pandas()` itu lazy untuk SELECT**; query belum dieksekusi sampai Anda memakai hasilnya; jangan membungkus objek lazy dan mengira datanya sudah ter-fetch. **Cursor session di-lock**; query panjang memblokir operasi lain di session yang sama; untuk paralelisme buat `ConnectionManager` terpisah. **`build_sample_subquery_sql` pakai regex**; query CTE/subquery kompleks bisa dapat hasil sampling tidak terduga.


**Tabel temp:** prefix `__staging_`, `__new_`, `__migrate_`, `__delete_`, `__ctas_temp_`, `__export_` dibuat/drop saat operasi**, kalau proses di-kill tengah jalan, tabel temp bisa tertinggal (cek `SHOW TABLES LIKE '__%'`). **Partition column tidak boleh NULL**; pesan error konsisten "Partition columns cannot contain null values". **Partition timestamp di-encode `%3A`**, `HH:MM:SS` tersimpan `HH%3AMM%3ASS` di HDFS, decode otomatis saat `to_pandas()/to_polars()`. **`tail()` wajib `order_by`**, Impala tidak punya "baris terakhir" tanpa urutan.


**Export & lainnya:** `to_parquet` mewajibkan pola `db.table` di query; safety check menolak export tanpa `WHERE` (kecuali `skip_safety_check=True`), ini proteksi against full-table download; mengubah satu logika biasanya berarti mengubah **dua varian** (pandas & polars), selalu grep kedua varian. **Jangan menambah `__init__.py` di `lisa/utility/`** sembarangan**, bisa mengubah perilaku packaging.

---


## 10. Glosarium


| Istilah | Arti |

|---|---|

| **Pyla** | Nama library ini ( modul `utility/pyla` di package `lisa`/`mira`) |

| **mira / lisa** | Channel distribusi: mira = dev (zip), lisa = production (rilis tim). Lihat [2](#2-mira-vs-lisa) |

| **dpa-lisa** | Nama paket pip production di registry internal (versi saat ini 4.0.0); import tetap `lisa.utility.pyla` |

| **CML** | Cloudera Machine Learning - platform runtime target |

| **Impala** | MPP SQL engine di atas HDFS; diakses via HiveServer2/Thrift |

| **impyla** | Driver Python Thrift untuk HiveServer2 (dipakai `connection.py`) |

| **Kerberos / GSSAPI** | Autentikasi wajib koneksi (`auth_mechanism="GSSAPI"`, service `impala`) |

| **CTAS** | `CREATE TABLE ... AS SELECT` - inti operasi query→tabel |

| **Staging table** | Tabel temp `__staging_...` penampung data masuk saat upsert |

| **Partition migration** | Teknik ganti schema partition via CTAS+drop+rename (Impala tak bisa ALTER kolom partition) |

| **ACID / transactional table** | Tabel Impala dengan `transactional=true`; tidak didukung jalur write biasa → auto-converted |

| **Schema cache** | Cache `{table: (data_cols, part_cols)}` di `TableManager` untuk hindari DESCRIBE berulang |

| **Shadow column (`__pyla_`)** | Alias kolom saat export partitioned agar file parquet tetap memuat kolom partition + struktur folder |

| **`%3A` encoding** | URL-encoding `:` pada nilai partition timestamp (`HH%3AMM%3ASS`) |

| **`_NoOpProgress`** | Null-object progress saat `show_progress=False` |

| **`ImpylaPandasFrame`** | Subclass `pd.DataFrame` dengan display options lokal (max_columns/max_rows/float_format) |

| **`_NOTSET`** | Sentinel "argumen tidak diberikan" (beda dari `None` eksplisit) |

| **`detect_query_type`** | Klasifikasi query: `select` (lazy) vs `direct` (langsung) |

| **Row group** | Blok baris dalam file Parquet; merge col-chunk dilakukan per row-group index |

| **snappy** | Kompresi Parquet yang dipakai semua tulisan Pyla |

| **256 MB split** | Target ukuran file Parquet hasil `write()`; dihitung dari sampling 500 baris |

