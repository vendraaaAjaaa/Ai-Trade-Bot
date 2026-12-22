# trendbot: bot sinyal trend-following multi-koin (paper trading)

Folder ini berdiri sendiri: ditulis dalam Python dan **terpisah dari bot TypeScript di root repo**
(tidak memakai `src/`, `.env`, atau modul apa pun dari sana). Jalankan semua perintah dari `trendbot-py/`.

Bot ini **tidak mengirim order sungguhan**. Sekali sehari ia membaca harga penutupan harian,
menghitung sinyal, mencatat transaksi simulasi, dan mengirim laporan (Telegram atau layar).

## Menjalankan

Butuh Python 3.11 ke atas (diuji dengan 3.13).

    pip install -r requirements.txt
    python -m pytest -q                      # harus lulus semua
    cp config/config.example.toml config/config.toml
    python -m trendbot run --config config/config.toml

Jalankan **sekali sehari antara 07:00 dan 19:00 WIB**. Bar harian Binance tutup pukul 00:00 UTC
(07:00 WIB). Setelah pukul 19:00 WIB bot menolak bertransaksi ("stale data") karena harga
penutupan sudah terlalu lama. Menjalankan dua kali pada hari yang sama tidak menimbulkan
transaksi ganda.

Telegram (opsional; tanpa ini laporan tampil di layar):

    export TELEGRAM_BOT_TOKEN=...            # PowerShell: $env:TELEGRAM_BOT_TOKEN="..."
    export TELEGRAM_CHAT_ID=...              # PowerShell: $env:TELEGRAM_CHAT_ID="..."

Jangan tulis token di dalam file proyek.

Penjadwalan otomatis: cron (Linux/macOS) atau Task Scheduler (Windows) di komputer atau VPS
milik sendiri, misalnya pukul 07:10 WIB.

**Sumber data belum diuji ke server asli.** Bot mengambil harga publik Binance lewat REST.
Server pengembangan tidak bisa mengaksesnya, jadi hanya pembacaan formatnya yang diuji.
Jika Binance tidak bisa diakses dari jaringan Anda, pakai file sendiri:

    python -m trendbot run --config config/config.toml --csv-folder data/

(satu file `SYMBOL.csv` per koin, kolom `date,close`, sebaiknya minimal 400 hari).

## Aturan dalam satu paragraf

Untuk tiap koin, 9 kanal Donchian (5 sampai 360 hari): beli saat harga penutupan menjadi
tertinggi dalam n hari, keluar saat jatuh ke garis tengah kanal. Porsi sinyal = kanal yang
sedang "naik" dibagi 9. Ukuran posisi dibagi menurut volatilitas (koin liar mendapat porsi
lebih kecil) dan diskalakan ke target volatilitas portofolio. Sinyal sedikit atau pasar liar
berarti sebagian besar modal diam sebagai kas.

## Pengaturan penting (config.toml)

| Kunci | Bawaan | Arti |
|---|---|---|
| `symbols` | 10 koin besar | daftar koin; tinjau berkala (lihat Batasan) |
| `market` | `spot` | `futures` memakai harga perpetual |
| `allow_short` | `false` | hanya untuk futures; hasil uji tidak menunjukkan keunggulan |
| `target_vol` | 0.25 | menaikkan = untung dan rugi membesar sebanding |
| `max_gross` | 1.0 | total eksposur dibanding modal; di atas 1 = leverage (futures saja, maks 3) |
| `max_coin` | 0.5 | porsi maksimum satu koin |
| `funding_annual` | 0.0 | futures: isi 0.10 agar paper memotong biaya funding |
| `[guard]` | 15% / 25% | drawdown 15%: posisi setengah; 25%: semua ditutup 30 hari |

Mode selain `paper` ditolak oleh program.

## Pengaman

- Data basi: tidak ada transaksi.
- Harga koin yang sedang dipegang hilang atau nol: tidak ada transaksi hari itu.
- Harga koin yang tidak dipegang hilang: koin itu dilewati, yang lain tetap jalan.
- Koin bergerak lebih dari 80% dalam sehari: hanya boleh dikurangi atau ditutup, tidak ditambah.
- Daftar hindari manual: `overlay = "blackout"` dan `config/blackout.json`
  (contoh di `config/blackout.example.json`). Hanya bisa mengecilkan posisi.

## Filter AI: belum tersambung

`trendbot/overlay.py` berisi `LLMOverlay`: model bahasa membaca berita dan hanya boleh
**mengecilkan** posisi. Ia belum disambungkan ke API model atau sumber berita mana pun, dan
efeknya tidak bisa diuji pada data masa lalu. Sekarang bot murni berbasis aturan.

## Batasan

- Hasil uji masa lalu bukan jaminan hasil ke depan. Periode 2022-2026 jauh lebih lemah
  daripada 2016-2021.
- Daftar 10 koin di contoh dipilih dengan pengetahuan hari ini. Koin yang dulu besar lalu
  hilang tidak ada di situ, sehingga menguji daftar tetap ini ke masa lalu akan terlalu optimistis.
- Paper trading mengisi order pada harga penutupan. Order sungguhan akan sedikit berbeda.
- Funding futures hanya diperkirakan (angka tetap), bukan data funding asli.

## Folder

- `trendbot/` kode bot
- `tests/` tes otomatis
- `research/` skrip pengujian; butuh dataset yang diunduh terpisah (Coin Metrics community
  data, shaferius/top100-crypto-analysis, harga BTC Bitstamp) serta `pyarrow`
