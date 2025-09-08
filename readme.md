# SIKD Scraper

Scraper ini digunakan untuk mengambil data **APBD (Anggaran & Realisasi)** dari portal [DJPK Kemenkeu](https://djpk.kemenkeu.go.id/portal/data/apbd), lalu menyimpannya ke PostgreSQL.
Saat ini script difokuskan untuk **Provinsi Riau**, tetapi bisa dengan mudah diubah untuk provinsi lain.

---

## 📦 Persiapan

1. **Clone repo / copy script**
   Pastikan kamu sudah punya file:

   * `main.py` → script utama
   * `requirements.txt` → daftar dependensi Python

2. **Buat virtual environment (venv)**

   ```bash
   python3 -m venv venv
   source venv/bin/activate   # Linux / macOS
   venv\Scripts\activate      # Windows PowerShell
   ```

3. **Install dependensi**

   ```bash
   pip install -r requirements.txt
   ```

---

## ⚙️ Konfigurasi

Edit bagian `DB_CONFIG` di `main.py` sesuai dengan database PostgreSQL kamu:

```python
DB_CONFIG = {
    "dbname": "namadbmu",
    "user": "username",
    "password": "password",
    "host": "localhost",
    "port": "5432",
}
```

Buat tabel target di database:

```sql
CREATE TABLE public.data_sikd (
    id serial PRIMARY KEY,
    nama_akun text,
    id_provinsi int,
    id_daerah int,
    kode_akun text,
    nilai_anggaran numeric,
    nilai_realisasi numeric,
    tahun int,
    bulan int
);
```

---

## ▶️ Menjalankan Scraper

Jalankan script:

```bash
python main.py
```

Scraper akan otomatis:

* Ambil daftar **pemda** di Provinsi Riau dari endpoint resmi DJPK
* Loop setiap pemda
* Ambil data APBD via HTML (fallback ke CSV jika gagal)
* Simpan hasil ke tabel `data_sikd`

Output akan menampilkan progres seperti:

```
Daftar pemda Riau (13): {'00': 'Provinsi Riau', '01': 'Kab. Bengkalis', ...}

Scraping Kab. Bengkalis (01) ...
  ✓ 31 baris masuk DB untuk Kab. Bengkalis (sumber: HTML)

Scraping Kab. Indragiri Hilir (02) ...
  ⚠️ HTML gagal setelah beberapa percobaan, coba fallback CSV…
  ✓ 28 baris masuk DB untuk Kab. Indragiri Hilir (sumber: CSV)
```

---

## 📌 Catatan

* Default: `PROVINSI = "04"` (Riau), `TAHUN = 2025`, `BULAN = 9`.
  Ubah sesuai kebutuhan di `main.py`.
* Script sudah ada **retry** dan **fallback ke CSV** bila parsing HTML gagal.
* `kode_akun` saat ini diisi dengan `lvl1`, `lvl2`, `detail` (atau `unknown` untuk fallback CSV).
