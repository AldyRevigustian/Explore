# Tes beban di Windows, tanpa Docker

Menjalankan API dan Locust langsung di Windows, di **core yang terpisah**,
tanpa Docker. Tujuannya membuktikan kapasitas API pada perangkat keras yang
sehat, untuk disandingkan dengan angka server kantor.

Secara default memakai **Postgres sungguhan** — jalur kode yang sama persis
dengan produksi, termasuk pembangunan snapshot. Ada mode tanpa database
kalau Postgres tidak tersedia.

File-file ini berdiri sendiri dan tidak mengubah apa pun yang dipakai
produksi:

| File | Fungsi |
|---|---|
| `win_make_snapshot.py` | Bangun snapshot sintetis (hanya untuk mode tanpa database) |
| `win_app.py` | API yang memuat snapshot itu (hanya untuk mode tanpa database) |
| `win_serve_api.py` | N proses API, satu core dan satu port masing-masing |
| `win_locustfile.py` | User Locust yang menyebar ke semua port API |
| `win_run_test.py` | Menjalankan semuanya, mencetak hasil kedua sisi |

## Persiapan

```
pip install fastapi uvicorn orjson numpy pyyaml pydantic locust httptools psutil
```

**`httptools` dan `psutil` bukan pelengkap.** Tanpa `httptools`, uvicorn
memakai parser HTTP pure-Python dan yang terukur jadi parser itu, bukan API.
Tanpa `psutil`, core tidak bisa dipisah dan Locust akan merebut CPU dari
service yang sedang diukur — kesalahan yang membuat investigasi di server
kantor berputar-putar berhari-hari.

## Jalankan — dengan Postgres (default)

```
python win_run_test.py
```

Itu saja. Worker pertama membangun snapshot dari Postgres sambil yang lain
menunggu di balik lock, lalu semuanya memuatnya dan tes dimulai: 2500 user,
ramp 100/detik, 120 detik.

Koneksi database diambil dari `configs/pg_db_conf.yaml`, dan tiap key bisa
ditimpa lewat environment:

```
set PG_HOST=127.0.0.1
set PG_PORT=5432
set PG_USER=postgres
set PG_PASSWORD=rahasia
set PG_DATABASE=postgres
set PG_SCHEMA=public
set API_PYISSUE=nurture
python win_run_test.py
```

Membangun snapshot dari 30 juta baris memakan beberapa menit; kemajuannya
dilaporkan tiap 30 detik. Kalau koneksi database salah, prosesnya berhenti
dalam hitungan detik dan mencetak error-nya — tidak menunggu sampai timeout.

Snapshot ditulis ke `.\win_snapshot\` (bukan `C:\tmp`), jadi mudah dihapus
kalau ingin membangun ulang.

## Jalankan — tanpa Postgres

```
python win_make_snapshot.py
python win_run_test.py --source synthetic
```

Snapshot sintetis dengan bentuk yang sama: jumlah nasabah sama, jumlah pygroup
sama, `cust_no` rapat sehingga tabel indeks terbentuk persis seperti di
produksi. Yang diukur adalah jalur request, dan jalur itu identik.

## Pembagian core

Di laptop 16 core, pembagian defaultnya:

```
API    : 8 proses, port 8001-8008, core 0-7
Locust : 8 worker,                 core 8-15
```

Keduanya tidak pernah bertemu, jadi generator tidak bisa mencuri CPU dari API.

Pilihan lain:

```
python win_run_test.py --users 500 --run-time 60s
python win_run_test.py --api-workers 4 --locust-workers 4
python win_run_test.py --payload 100
python win_run_test.py --source synthetic
```

## Membaca hasilnya

Keluarannya dua bagian. Yang pertama dari Locust — apa yang dilihat klien:

```
  HASIL
    request        : 23801  gagal 0
    throughput     : 951 rps
    rata-rata      : 1.9 ms
    p95            : 2 ms
    p99            : 50 ms
```

Yang kedua dari `/status` tiap worker — apa yang diukur service tentang
dirinya sendiri:

```
  SISI SERVER (dari /status, tiap worker punya port sendiri)
      port     served   p99_ms   lag_avg   lag_max   shed
      8001       7457      0.3      0.82      21.6      0
      8002       8221      0.3      0.87      24.1      0
      8003       8130      0.3      0.74      19.9      0
```

Yang perlu dilihat:

| | Artinya |
|---|---|
| `p95` < 100 ms | API memenuhi requirement di mesin ini |
| `served` seimbang antar port | Beban terbagi rata |
| `p99_ms` jauh lebih kecil dari p95 Locust | Waktunya habis di luar handler |
| `lag_avg` kecil (< 2 ms) | Event loop tidak tertinggal |
| `shed` = 0 | Admission control tidak pernah menolak |

Bandingkan `lag_avg`/`lag_max` di sini dengan server kantor, yang melaporkan
`lag_avg` 13 ms dan `lag_max` 7.000 ms
([INVESTIGATION.md](INVESTIGATION.md) §2.2).

## Tiga hal Windows yang ditangani khusus

Kalau Anda membandingkan dengan `serve.py` (versi Linux), perbedaannya bukan
gaya melainkan keharusan:

**uvloop tidak ada di Windows.** Dipakai event loop asyncio bawaan. Ini
memang membuat Windows sedikit lebih lambat per request dibanding Linux —
kalau angkanya tetap bagus, itu justru memperkuat kesimpulan.

**SO_REUSEPORT tidak ada di Windows**, jadi worker tidak bisa berbagi satu
socket listen. Tiap worker diberi **port sendiri** dan Locust menyebar ke
semuanya. Hasil sampingannya bagus: tidak ada balapan `accept()` sama sekali,
jadi ketimpangan pembagian koneksi yang sempat jadi tersangka di Linux tidak
mungkin terjadi di sini.

**`SelectorEventLoop` di Windows memakai `select()`**, yang mentok di 512
socket dan melambat seiring jumlah koneksi. `ProactorEventLoop` memakai IOCP
dan tidak punya batas itu. Uvicorn di beberapa versi memasang Selector
sendiri, jadi policy diset eksplisit lalu uvicorn dijalankan dengan
`loop="none"` supaya tidak menimpanya.

## Yang sudah diverifikasi dan yang belum

**Diuji langsung:** seluruh alur berjalan penuh — snapshot dibangun, N proses
API start di N port dan memuat snapshot, Locust master dan worker terhubung,
beban jalan, ringkasan kedua sisi tercetak. Beban terbagi rata antar port
(7.457 / 8.221 / 8.130), nol kegagalan, `p99` sisi server 0,3 ms.

**Belum diuji di Windows sungguhan:** pemasangan policy Proactor, pinning
core lewat psutil di Windows, dan perilaku `subprocess` Windows. Ketiganya
ditulis sesuai dokumentasi dan punya jalur aman kalau gagal — pinning yang
gagal hanya mencetak peringatan, tidak menghentikan tes.

Kalau ada yang meleset di Windows, gejalanya akan terlihat jelas di keluaran:
`[worker] port 8001 tanpa pinning (psutil belum terpasang)` atau
`http=h11` alih-alih `http=httptools`.

## Kalau hasilnya bagus di sini

Itu menjadi titik data keempat, di mesin ketiga, dengan tumpukan yang berbeda
lagi — kali ini tanpa Docker sama sekali, jadi jaringan container juga keluar
dari daftar tersangka.

Catat hasilnya di [INVESTIGATION.md](INVESTIGATION.md) di samping angka
laptop Docker dan server kantor.
