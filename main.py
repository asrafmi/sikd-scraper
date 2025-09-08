#!/usr/bin/env python3
import time
import re
import csv
from io import StringIO
from decimal import Decimal

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from bs4 import BeautifulSoup
import psycopg2
import sys

# ===============================
# KONFIGURASI
# ===============================
DB_CONFIG = {
    "dbname": "postgres",
    "user": "postgres",
    "password": "123456",
    "host": "localhost",
    "port": "5432"
}

PROVINSI = "04"   # Riau
TAHUN = 2025
BULAN = 9         # September

BASE_PAGE = "https://djpk.kemenkeu.go.id/portal/data/apbd"
PEMDA_API = "https://djpk.kemenkeu.go.id/portal/pemda/{prov}/{tahun}"
CSV_API = "https://djpk.kemenkeu.go.id/portal/csv_apbd"

REQ_TIMEOUT = 30          # detik
PARSE_RETRY = 6           # coba parse max 6x
PARSE_RETRY_SLEEP = 2.5   # jeda antar percobaan parse
SLEEP_BETWEEN_PEMDA = 1.5 # jeda antar pemda (rate-limit friendly)

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/137 Safari/537.36"

# ===============================
# HTTP SESSION dengan RETRY
# ===============================
def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": UA})
    retry = Retry(
        total=5,
        connect=5,
        read=5,
        backoff_factor=1.2,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    s.mount("http://", adapter)
    s.mount("https://", adapter)
    return s

# ===============================
# UTIL PARSE ANGKA & LEVEL
# ===============================
NUM_CLEAN_RE = re.compile(r"[^0-9,\.\-]")

def parse_number(val: str) -> Decimal:
    if not val:
        return Decimal(0)
    v = val.strip()
    if v in {"-", ""}:
        return Decimal(0)

    # ambil multiplier (M = juta, T = triliun)
    mult = Decimal(1)
    if " M" in v or v.endswith("M"):
        mult = Decimal(1_000_000)
    elif " T" in v or v.endswith("T"):
        mult = Decimal(1_000_000_000_000)

    v = NUM_CLEAN_RE.sub("", v)  # sisakan angka, koma, titik, minus
    # format lokal id: 9.563,71  -> 9563.71
    v = v.replace(".", "").replace(",", ".")
    try:
        return Decimal(v) * mult
    except Exception:
        return Decimal(0)

def detect_level(tr, td_label) -> str:
    """Deteksi level akun:
       - warna baris: #d9edf7 (lvl1), #faf2cc (lvl2)
       - indentasi: text-indent 2em (lvl2), 4em (detail)
    """
    style_tr = (tr.get("style") or "").lower()
    if "#d9edf7" in style_tr:
        return "lvl1"
    if "#faf2cc" in style_tr:
        return "lvl2"

    style_td = (td_label.get("style") or "").lower()
    m = re.search(r"text-indent:\s*([0-9\.]+)em", style_td)
    if m:
        indent = float(m.group(1))
        if indent >= 4:
            return "detail"
        if indent >= 2:
            return "lvl2"

    return "detail"

def get_targets_from_m_daerah(conn, tahun: int):
    """
    Ambil semua baris target dari m_daerah untuk tahun tertentu.
    Kembalikan list dict: {id_daerah, kode_prop, kode_kab, nama_daerah}
    """
    sql = """
        SELECT id_daerah, kode_prop, kode_kab, nama_daerah
        FROM public.m_daerah
        WHERE tahun = %s
          AND kode_prop IS NOT NULL
          AND kode_kab IS NOT NULL
          AND COALESCE(is_deleted,0) = 0
        ORDER BY kode_prop, kode_kab
    """
    cur = conn.cursor()
    cur.execute(sql, (tahun,))
    rows = cur.fetchall()
    cur.close()

    targets = []
    for (id_daerah, kode_prop, kode_kab, nama_daerah) in rows:
        # bpchar(2) -> strip spasi & pastikan 2 digit
        prov = str(kode_prop).strip().zfill(2)
        kab  = str(kode_kab).strip().zfill(2)
        targets.append({
            "id_daerah": int(id_daerah),
            "kode_prop": prov,          # untuk parameter DJPK (string '01'..'38')
            "kode_kab": kab,            # untuk parameter DJPK (string '00'..)
            "nama_daerah": nama_daerah,
        })
    return targets

def print_progress(done: int, total: int, total_rows_inserted: int):
    pct = (done / total * 100) if total else 0
    msg = f"[{done}/{total}] {pct:6.2f}%  |  total rows inserted: {total_rows_inserted}"
    # tulis di baris yang sama
    sys.stdout.write("\r" + msg)
    sys.stdout.flush()

# ===============================
# SCRAPING
# ===============================
def get_pemda_list(session: requests.Session, prov: str, tahun: int) -> dict:
    url = PEMDA_API.format(prov=prov, tahun=tahun)
    r = session.get(url, timeout=REQ_TIMEOUT)
    r.raise_for_status()
    return r.json()  # { "00": "Provinsi Riau", "01": "Kab. ...", ... }

def fetch_apbd_html(session: requests.Session, prov: str, pemda: str, tahun: int, bulan: int) -> str | None:
    params = {"periode": bulan, "tahun": tahun, "provinsi": prov, "pemda": pemda}
    for attempt in range(1, PARSE_RETRY + 1):
        resp = session.get(BASE_PAGE, params=params, timeout=REQ_TIMEOUT)
        if resp.status_code >= 400:
            time.sleep(PARSE_RETRY_SLEEP)
            continue

        soup = BeautifulSoup(resp.text, "html.parser")
        table = soup.select_one("#tbl_data table")
        if table:
            return resp.text  # ada tabel → sukses

        # belum ada tabel (mungkin masih "loading" di server)
        time.sleep(PARSE_RETRY_SLEEP)

    return None  # gagal setelah beberapa percobaan

def parse_apbd_from_html(html_text: str):
    soup = BeautifulSoup(html_text, "html.parser")
    table = soup.select_one("#tbl_data table")
    if not table:
        return []

    rows = []
    tbody = table.find("tbody")
    for tr in tbody.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 4:
            continue

        td_label = tds[1]
        nama_akun = td_label.get_text(strip=True)
        anggaran = parse_number(tds[2].get_text(strip=True))
        realisasi = parse_number(tds[3].get_text(strip=True))
        level = detect_level(tr, td_label)

        # skip baris kosong aneh
        if not nama_akun:
            continue

        rows.append({
            "nama_akun": nama_akun,
            "nilai_anggaran": anggaran,
            "nilai_realisasi": realisasi,
            "kode_akun": level,  # sementara pakai level
        })
    return rows

def fetch_from_csv_fallback(session: requests.Session, prov: str, pemda: str, tahun: int, bulan: int):
    """Fallback jika HTML gagal. Level tidak tersedia → kode_akun='unknown'."""
    params = {"type": "apbd", "periode": bulan, "tahun": tahun, "provinsi": prov, "pemda": pemda}
    r = session.get(CSV_API, params=params, timeout=REQ_TIMEOUT)
    r.raise_for_status()
    csv_text = r.text

    rows = []
    reader = csv.reader(StringIO(csv_text))
    header = None
    for i, row in enumerate(reader):
        if i == 0:
            header = [c.strip().lower() for c in row]
            continue
        # cari kolom by name defensif
        try:
            idx_akun = header.index("akun")
            idx_ang = header.index("anggaran/pagu")
            idx_real = header.index("realisasi")
        except ValueError:
            # format berubah? fallback ke posisi umum
            if len(row) < 4:
                continue
            idx_akun, idx_ang, idx_real = 0, 2, 3

        nama_akun = row[idx_akun].strip()
        anggaran = parse_number(row[idx_ang])
        realisasi = parse_number(row[idx_real])

        if not nama_akun:
            continue

        rows.append({
            "nama_akun": nama_akun,
            "nilai_anggaran": anggaran,
            "nilai_realisasi": realisasi,
            "kode_akun": "unknown",
        })
    return rows

# ===============================
# DB
# ===============================
def insert_to_db(conn, rows, daerah_map, tahun, bulan):
    """
    daerah_map: {id_daerah, kode_prop (str '04'), kode_kab, nama_daerah}
    Simpan:
      id_provinsi = int(kode_prop)
      id_daerah   = int(id_daerah dari m_daerah)
      nama_daerah = nama_daerah dari m_daerah
    """
    cur = conn.cursor()
    sql = """
        INSERT INTO public.data_sikd
        (nama_akun, id_provinsi, id_daerah, nama_daerah, kode_akun, nilai_anggaran, nilai_realisasi, tahun, bulan)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
    """
    for row in rows:
        cur.execute(sql, (
            row["nama_akun"],
            int(daerah_map["kode_prop"]),   # <- dari m_daerah (int di DB)
            int(daerah_map["id_daerah"]),   # <- dari m_daerah
            daerah_map["nama_daerah"],
            row["kode_akun"],
            row["nilai_anggaran"],
            row["nilai_realisasi"],
            tahun,
            bulan,
        ))
    conn.commit()
    cur.close()


# ===============================
# MAIN
# ===============================
def main():
    session = make_session()
    conn = psycopg2.connect(**DB_CONFIG)

    targets = get_targets_from_m_daerah(conn, TAHUN)
    total_targets = len(targets)
    print(f"Total target dari m_daerah (tahun {TAHUN}): {total_targets}")

    processed = 0
    total_rows_inserted = 0

    # cetak progress awal
    print_progress(processed, total_targets, total_rows_inserted)

    for t in targets:
        prov_str = t["kode_prop"]   # '01'..'38'
        pemda_str = t["kode_kab"]   # '00'..'xx'

        # info singkat per target (di atas progress bar)
        sys.stdout.write("\n")  # pindah baris dari progress
        print(f"→ Scraping {t['nama_daerah']} (prov={prov_str}, pemda={pemda_str}) ...")

        html = fetch_apbd_html(session, prov_str, pemda_str, TAHUN, BULAN)
        if html is not None:
            rows = parse_apbd_from_html(html)
            source = "HTML"
        else:
            print("  ⚠️ HTML gagal, fallback CSV…")
            rows = fetch_from_csv_fallback(session, prov_str, pemda_str, TAHUN, BULAN)
            source = "CSV"

        if rows:
            insert_to_db(conn, rows, t, TAHUN, BULAN)
            total_rows_inserted += len(rows)
            print(f"  ✓ {len(rows)} baris masuk DB untuk {t['nama_daerah']} (sumber: {source})")
        else:
            print("  ❌ Tidak ada data")

        processed += 1
        print_progress(processed, total_targets, total_rows_inserted)

        time.sleep(SLEEP_BETWEEN_PEMDA)

    conn.close()
    # setelah selesai, pindahkan kursor ke baris baru agar prompt rapi
    sys.stdout.write("\nSelesai.\n")



if __name__ == "__main__":
    main()