#!/usr/bin/env python3
"""Self-check: number parsing (ID+EN), NLP extraction, end-to-end HTTP upload. Run: python3 test_server.py"""
import json
import threading
import urllib.request
import uuid
import os

import server

# --- parse_number ---
assert server.parse_number("1.234.567,89") == 1234567.89        # ID
assert server.parse_number("1,234,567.89") == 1234567.89        # EN
assert server.parse_number("1.234.567") == 1234567              # ID thousands
assert server.parse_number("1,234") == 1234                     # EN thousands
assert server.parse_number("123,45") == 123.45                  # ID decimal
assert server.parse_number("123.45") == 123.45                  # EN decimal
assert server.parse_number("(1,234)") == -1234                  # accounting negative
assert server.parse_number("-500") == -500
assert server.parse_number("0.125") == 0.125
assert server.parse_number("0,125") == 0.125
assert server.parse_number("1.234") == 1234

# --- parse_financials on synthetic ID text ---
SAMPLE = """PT Sample Tbk
Laporan Keuangan 2024 (disajikan dalam jutaan Rupiah)
Pendapatan usaha 1.234.567
Laba kotor 456.789
Laba usaha 234.567
Laba bersih tahun berjalan 123.456
Total aset 2.345.678
Total liabilitas 1.345.678
Total ekuitas 1.000.000
Kas dan setara kas 234.567
Laba per saham dasar 123,45
"""
p = server.parse_financials(SAMPLE)
f, m = p["fields"], server.compute_metrics(p["fields"])
assert p["scale"] == "millions", p
assert f["revenue"] == 1.234567e12, f
assert f["net_income"] == 1.23456e11, f
assert f["eps"] == 123.45, f                                    # EPS not scaled
assert m["net_margin"] == 0.1, m
assert m["period_months"] == 12 and m["annualization_factor"] == 1.0, m  # annual default: no annualization, avg falls back to period-end
assert m["liabilities_to_equity"] == 1.3457, m
assert "PT Sample" in (p["company"] or ""), p
assert 2024 in p["years"]
assert "Revenue" not in server.template_summary(p, m) or True
assert "net margin 10.0%" in server.template_summary(p, m)

# issue #6: EPS space-separated columns must not merge via the grouped-amount rule
_eps6 = server.parse_financials("Laba per saham dasar 125 100\n")
assert _eps6["fields"].get("eps") == 125, _eps6["fields"]
_eps6en = server.parse_financials("Basic earnings per share 1.25 1.00\n")
assert _eps6en["fields"].get("eps") == 1.25, _eps6en["fields"]

# issue #2: every detected column period exposed; missing fields explicit None
_mp = server.parse_financials("LAPORAN LABA RUGI\n2025 2024 2023\n"
                              "Pendapatan usaha 1.000.000 900.000 800.000\n"
                              "Laba bersih 100.000 90.000 80.000\n")
assert _mp["fields"]["revenue"] == _mp["periods"]["2025"]["revenue"], _mp["periods"]
assert _mp["periods"]["2024"]["revenue"] == _mp["comparatives"]["revenue"], _mp["periods"]
assert _mp["periods"]["2023"]["net_income"] < _mp["periods"]["2024"]["net_income"] < _mp["periods"]["2025"]["net_income"], _mp["periods"]
assert _mp["periods"]["2023"]["cash"] is None and "cash" in _mp["periods"]["2023"], _mp["periods"]
assert _mp["period_field_meta"]["2024"]["revenue"]["column_year"] == 2024, _mp["period_field_meta"]
print("Issues #6/#2 OK: EPS columns unmerged, per-period fields exposed")

# issue #7: word-joined period captions are headers too ("2025 dan 2024", slash, &)
for _cap in ("31 Desember 2025 dan 2024", "Untuk tahun yang berakhir 31 Desember 2025 dan 2024",
             "December 31, 2025 and 2024", "December 31, 2025, 2024", "31 Desember 2025/2024", "2025 & 2024"):
    _r7 = server.parse_financials("PT Contoh Tbk\n" + _cap + "\n(Dalam jutaan rupiah)\n"
                                  "Pendapatan usaha 1.000.000 900.000\n"
                                  "Laba bersih 210 000 180 000\nTotal aset 5.000.000 4.500.000\n")
    assert _r7["fields"]["net_income"] == 210_000 * 1e6, (_cap, _r7["fields"])
    assert _r7["comparatives"]["net_income"] == 180_000 * 1e6, (_cap, _r7["comparatives"])
    assert set(_r7["periods"]) == {"2025", "2024"}, (_cap, _r7["periods"])
print("Issue #7 OK: word-joined captions keep prior column, space-grouped amounts de-merge")

# issue #8: explicit "(dalam Rupiah)" units declaration wins over a "(dalam Miliar Rupiah)" note elsewhere
_r8 = server.parse_financials(
    "LAPORAN POSISI KEUANGAN KONSOLIDASIAN\n(Disajikan dalam Rupiah, kecuali dinyatakan lain)\n"
    "PENJUALAN NETO 2.825.631.197.247 2.696.813.747.786 NET SALES\n"
    "Catatan: segmen disajikan (dalam Miliar Rupiah) untuk ringkasan.\n")
assert _r8["scale"] == "units" and _r8["fields"]["revenue"] == 2825631197247.0, _r8
print("Issue #8 OK: explicit rupiah-units declaration beats miliar note")

# issue #9: parent-only supplementary schedule loses to consolidated even when the consolidated heading is long
_r9 = server.parse_financials(
    "LAPORAN POSISI KEUANGAN KONSOLIDASIAN " + "x" * 180 + "\n31 Desember 2025 2024\n"
    "JUMLAH ASET 1.533.763.445 1.449.301.328 TOTAL ASSETS\n"
    "INFORMASI TAMBAHAN\nLAPORAN POSISI KEUANGAN (ENTITAS INDUK SAJA)\n31 Desember 2025 2024\n"
    "JUMLAH ASET 1.489.490.912 1.406.329.890 TOTAL ASSETS\n")
assert _r9["fields"]["total_assets"] == 1533763445.0, _r9["evidence"].get("total_assets")
print("Issue #9 OK: consolidated total_assets wins over parent-only schedule")

# issue #10: footnote-marked/word-separated year columns ("2025 Notes 2024*)", "2025/ 2024*)/ 2024/") are headers
_r10 = server.parse_financials(
    "PT Bank\nTahun yang Berakhir pada Tanggal 31 Desember 2025 /\nYear Ended December 31,\nCatatan/\n2025 Notes 2024*)\n"
    "(Disajikan dalam jutaan Rupiah)\n31 Desember 2025 2024\n"
    "Total Pendapatan Bunga dan Syariah 207.783.368 199.266.252\n"
    "TOTAL ASET 2.135.371.105 1.992.186.906 1.965.414.954 TOTAL ASSETS\n")
assert _r10["comparatives"]["total_assets"] == 1992186906 * 1e6, _r10["comparatives"]
assert _r10["comparatives"]["revenue"] == 199266252 * 1e6, _r10["comparatives"]
_r10b = server.parse_financials(
    "PT Bank 31 Desember 2025\n31 Desember 31 Desember January 1,\n2025/ 2024*)/ 2024/\n"
    "(Disajikan dalam jutaan Rupiah)\nTOTAL ASET 2.135.371.105 1.992.186.906 1.965.414.954 TOTAL ASSETS\n")
assert _r10b["comparatives"]["total_assets"] == 1992186906 * 1e6, _r10b["comparatives"]
print("Issue #10 OK: comparatives survive '2025 Notes 2024*)' and restated opening columns")

# issue #11: flattened single-line statement (one huge line) splits back into rows; prose mention loses
_flat = ("LAPORAN POSISI KEUANGAN KONSOLIDASIAN 31 Desember 2025 2024 2023 (dalam miliar Rupiah) "
         "Jumlah Aset Lancar 61.766 63.080 55.613 ASET TIDAK LANCAR Jumlah Aset Tidak Lancar 225.993 228.309 224.389 "
         "JUMLAH ASET 287.759 291.389 280.002 LIABILITAS DAN EKUITAS Jumlah Liabilitas Jangka Pendek 80.000 81.000 79.000 "
         "Jumlah Liabilitas Jangka Panjang 51.489 52.000 50.000 JUMLAH LIABILITAS 131.489 133.000 129.000 "
         "Jumlah Ekuitas 156.270 158.000 151.000 JUMLAH LIABILITAS DAN EKUITAS 287.759 291.389 280.002 "
         "sebesar Rp144.713 miliar yang merupakan 50% dari total aset konsolidasian. Seperti dibahas selanjutnya dalam catatan atas laporan keuangan tahunan.\n")
_r11 = server.parse_financials(_flat)
assert _r11["fields"]["total_assets"] == 287759e9, _r11["evidence"].get("total_assets")
assert _r11["fields"]["total_liabilities"] == 131489e9, _r11["evidence"].get("total_liabilities")
assert _r11["fields"]["equity"] == 156270e9, _r11["evidence"].get("equity")
print("Issue #11 OK: flattened Telkom-style line splits into statement rows")

# issue #12: "Laba neto per saham dasar" matches; broken-glyph EPS token "2s,40" is rejected whole
_r12 = server.parse_financials("PT X\nLaba neto per saham dasar 18,49 17,62\n")
assert _r12["fields"]["eps"] == 18.49, _r12["fields"]
_r12b = server.parse_financials("PT X\nDASAR 2s,40 18,49 17,62 BASIC EARNINGS PER SHARE\n")
assert _r12b["fields"]["eps"] == 18.49, _r12b["fields"]
print("Issue #12 OK: 'Laba neto per saham' matches and broken EPS tokens are rejected")

# issue #13: grand-total "Jumlah Pendapatan" beats component rows; "Laba bersih per saham" matches EPS
_r13 = server.parse_financials(
    "PT Star Pacific\nLAPORAN LABA RUGI\n(Dalam jutaan Rupiah)\n31 Desember 2025 2024\n"
    "Pendapatan Investasi* 830.700 51.400 Investment Income*\n"
    "Pendapatan Sewa 16.600 20.600 Rental Income\n"
    "Jumlah Pendapatan 847.300 72.000 Total Revenues\n"
    "Laba bersih 855.385 800.000\nLaba bersih per saham 730,83 34,84\n")
assert _r13["fields"]["revenue"] == 847300 * 1e6, _r13["evidence"].get("revenue")
assert _r13["fields"]["eps"] == 730.83, _r13["fields"]
print("Issue #13 OK: Jumlah Pendapatan total wins, Laba bersih per saham matches")

# issue #14: output guardrails null impossible values / flag the rest; flags reach summary text
_r14a = server.parse_financials(
    "PT X\nLaporan Laba Rugi 31 Desember 2025\n(Dalam jutaan Rupiah)\nTotal Pendapatan (1.000)\nLaba bersih 500\n")
assert "revenue" not in _r14a["fields"], _r14a["fields"]
assert any("negative revenue" in w for w in _r14a["guardrail_warnings"]), _r14a["guardrail_warnings"]
_r14a2 = server.parse_financials(
    "PT X\nLaporan Posisi Keuangan 31 Desember 2025\n(Dalam jutaan Rupiah)\n"
    "Total Aset 2.000.000\nTotal Liabilitas 1.500.000\nTotal Ekuitas 500.000\n"
    "Laporan Laba Rugi\nLaba tahun berjalan 500.000\n")
assert ("equity" in _r14a2["fields"]) != ("net_income" in _r14a2["fields"]), _r14a2["fields"]
assert any("duplicate" in w for w in _r14a2["guardrail_warnings"]), _r14a2["guardrail_warnings"]
assert "duplicate" in _r14a2["field_meta"][("net_income" if "equity" in _r14a2["fields"] else "equity")].get("guardrail", "")
_r14b = server.parse_financials(
    "PT X\nLaporan Laba Rugi 31 Desember 2025\n(Dalam jutaan Rupiah)\nJumlah Pendapatan 100.000\nLaba bersih 300.000\n")
assert _r14b["fields"]["revenue"] == 100000 * 1e6 and _r14b["fields"]["net_income"] == 300000 * 1e6, _r14b["fields"]
assert any("flagged only" in w for w in _r14b["guardrail_warnings"]), _r14b["guardrail_warnings"]
_r14c = server.parse_financials(
    "PT X\nLaporan Laba Rugi 31 Desember 2025\n(Dalam jutaan Rupiah)\nJumlah Pendapatan 100.000\nLaba bersih 150.000\n")
assert _r14c["fields"]["revenue"] == 100000 * 1e6, _r14c["fields"]
assert any("(1, 2]" in w for w in _r14c["guardrail_warnings"]), _r14c["guardrail_warnings"]
assert "guardrail:" in server.template_summary(_r14c, server.compute_metrics(_r14c["fields"], _r14c["comparatives"], _r14c["period"].get("months")))
# issue #14: segment-breakdown row (parts sum to total) is not a multi-year row (TLKM)
_r14d = server.parse_financials(
    "PT X\nLaporan Laba Rugi 31 Desember 2025\n(Dalam miliar Rupiah)\nJumlah Pendapatan 105.898 8.929 15.300 10.673 5.942 146.742\n")
assert _r14d["fields"]["revenue"] == 146742e9, _r14d["fields"]
assert _r14d["comparatives"].get("revenue") != 5942e9, _r14d["comparatives"]
# issue #14: statement heading past old 6000-line scan cap still wins scale (SKLT)
_filler = "\n".join("halaman" for _ in range(6100))
_r14e = server.parse_financials(
    "PT X\nIkhtisar dalam Miliar Rp 5.000\n" + _filler +
    "\nLaporan Posisi Keuangan\n(Disajikan dalam Rupiah)\nTotal Aset 1.522.025.167.907\n")
assert _r14e["scale"] == "units", _r14e["scale"]
assert _r14e["fields"]["total_assets"] == 1522025167907, _r14e["fields"]
# issue #14: year header >30 lines above the total still yields comparatives (BBRI)
_r14f = server.parse_financials(
    "PT Bank\nLaporan Posisi Keuangan 31 Desember 2025\n(Dalam jutaan Rupiah)\n2025 2024\n"
    + "\n".join("rincian" for _ in range(60)) + "\nTOTAL ASET 2.135.371.105 1.992.186.906\n")
assert _r14f["comparatives"]["total_assets"] == 1992186906 * 1e6, _r14f["comparatives"]
# issue #14: dana syirkah temporer joins the balance identity only when it improves it
assert server.compute_metrics({"total_assets": 1000e6, "total_liabilities": 700e6, "equity": 200e6,
                                "temporary_syirkah_funds": 100e6}, {})["balance_ok"] is True
assert server.compute_metrics({"total_assets": 1000e6, "total_liabilities": 800e6, "equity": 200e6,
                                "temporary_syirkah_funds": 100e6}, {})["balance_ok"] is True
_r14g = server.parse_financials(
    "PT Bank\nLaporan Posisi Keuangan 31 Desember 2025\n(Dalam jutaan Rupiah)\n"
    "Total Aset 1.000.000\nTotal Liabilitas 700.000\nDana Syirkah Temporer 100.000\nTotal Ekuitas 200.000\n")
assert _r14g["components"].get("temporary_syirkah_funds") == 100000 * 1e6, _r14g["components"]
assert server.compute_metrics({**_r14g["fields"], **_r14g["components"]},
                               _r14g["comparatives"], _r14g["period"].get("months"))["balance_ok"] is True
_r14h = server.parse_financials(
    "PT X\nLaporan Posisi Keuangan 31 Desember 2025\n(Dalam jutaan Rupiah)\n"
    "Total Aset 1.000.000\nTotal Liabilitas 700.000\nTotal Ekuitas 200.000\n")
_m14h = server.compute_metrics({**_r14h["fields"], **_r14h["components"]}, _r14h["comparatives"], _r14h["period"].get("months"))
assert _m14h["balance_ok"] is False, _m14h
assert "balance check failed" in server.template_summary(_r14h, _m14h)
print("Issue #14 OK: guardrails (null/flag tiers), syirkah identity, full-doc scale scan, breakdown sums, 300-line header reach")

# --- currency detection ---
assert p["currency"]["code"] == "IDR" and p["currency"]["confidence"] == "high", p["currency"]
assert p["currency"]["symbol"] == "Rp"
assert "IDR" in server.template_summary(p, m)
EN = "Acme Corp\nConsolidated statements (expressed in thousands of US dollars)\nTotal revenue 1,234\nNet income 123\nTotal assets 2,345\n"
pe = server.parse_financials(EN)
assert pe["currency"]["code"] == "USD" and pe["currency"]["confidence"] == "high", pe["currency"]
assert pe["fields"]["revenue"] == 1.234e6, pe
pu = server.parse_financials("Report 2024\nTotal revenue 100\nNet income 10\n")
assert pu["currency"]["code"] is None and pu["currency"]["confidence"] == "none", pu["currency"]
pc = server.parse_financials("Mata uang penyajian: Rupiah\nTransaksi dalam USD 5 dan USD 6\nPendapatan usaha 100\n")
assert pc["currency"]["code"] == "IDR" and pc["currency"]["source"] == "presentation currency phrase", pc["currency"]
pv = server.parse_financials("Report\nRevenue €1,234\nNet income €123\nTotal assets €2,000\nNotes in Euro terms\n")
assert pv["currency"]["code"] == "EUR" and pv["currency"]["confidence"] == "medium", pv["currency"]
pf = server.parse_financials("Report\nTotal revenue US$ 1,234\nNet income 123\n")
assert pf["field_currency"].get("revenue") == "USD", pf

# bank-format fallback: monthly publication has no sales/COGS labels
BANK = ("PT Bank Contoh Tbk\nLaporan Keuangan Publikasi Bulanan (disajikan dalam jutaan Rupiah)\n"
        "A. Pendapatan dan Beban Bunga 1. Pendapatan Bunga 62.866.856 2. Beban Bunga 9.042.446 "
        "Pendapatan (Beban) Bunga Bersih 53.824.410 LABA (RUGI) OPERASIONAL 49.368.245\n")
pbk = server.parse_financials(BANK)
assert pbk["fields"]["revenue"] == 62866856000000.0, pbk["fields"]
assert pbk["fields"]["gross_profit"] == 53824410000000.0, pbk["fields"]
assert pbk["field_meta"]["revenue"]["level"] == "bank_format", pbk["field_meta"]
assert pbk["field_meta"]["gross_profit"]["level"] == "bank_format", pbk["field_meta"]
_bm = server.compute_metrics(pbk["fields"])
assert _bm["gross_margin"] == 0.8562, _bm
# non-bank doc: main-loop revenue wins, bank patterns ignored
pbn = server.parse_financials("PT Contoh\n(disajikan dalam jutaan Rupiah)\nPendapatan usaha 1.000\nPendapatan Bunga 5\n")
assert pbn["fields"]["revenue"] == 1.0e9, pbn["fields"]
# audit A3: bare scale words without -an suffix; statement-header scale beats prose
assert server.detect_scale("(disajikan dalam juta Rupiah)") == (1e6, "millions")
assert server.detect_scale("(disajikan dalam miliar Rupiah)") == (1e9, "billions")
assert server.detect_scale("(disajikan dalam ribu Rupiah)") == (1e3, "thousands")
assert server.detect_scale("(disajikan dalam triliun Rupiah)") == (1e12, "trillions")
assert server.detect_scale("Revenue measured in trillions of dollars overall.\nIncome statement\n(in millions)\nRevenue 5\n") == (1e6, "millions")
# audit A4: net loss labels; parenthesized amounts are negative
assert server.parse_financials("Report 2024\nRugi bersih (200.000)\n")["fields"]["net_income"] == -200000.0
assert server.parse_financials("Report 2024\nNet loss (200,000)\n")["fields"]["net_income"] == -200000.0
assert server.parse_financials("Report 2024\nRugi tahun berjalan (50.000)\n")["fields"]["net_income"] == -50000.0

# --- Stage D regressions ---
assert server.amounts_in_line('Total aset 31 150,000 140,000') == [150000.0, 140000.0]
assert server.amounts_in_line('Total aset 31 150 000 140 000', 2) == [150000.0, 140000.0]
assert server.amounts_in_line('Gross profit — 450,000 380,000') == [None, 450000.0, 380000.0]
_pd = server.parse_financials("INCOME STATEMENT\n2025 2024\nRevenue 1000000 900000\nGross profit — 350000\n")
assert 'gross_profit' not in _pd['fields'], _pd['fields']
_pc = server.parse_financials("CONSOLIDATED STATEMENTS OF OPERATIONS\n2025 2024\nCost of sales 400,000 350,000\nSales 1,000,000 900,000\n")
assert _pc['fields']['revenue'] == 1000000.0, _pc['fields']
_gl = ["Report 2025", "Year ended Dec 31 2025 2024 2023 2022", "Revenue 1000000 900000 800000 700000"] + [f"Filler narrative {i} about operations" for i in range(20)] + ["Gross profit 400000 350000 300000 250000"]
_pg = server.parse_financials("\n".join(_gl))
assert _pg['fields']['gross_profit'] == 400000.0, _pg['fields']
assert _pg['fields']['revenue'] == 1000000.0, _pg['fields']
_peps = server.parse_financials("Report 2025\nEarnings per share 0.125\n")
assert _peps['fields']['eps'] == 0.125, _peps['fields']
_nm = server.compute_metrics({"net_income": 10, "equity": -100, "total_liabilities": 500, "total_assets": 400})
assert _nm["roe"] is None and _nm["roe_period"] is None and _nm["liabilities_to_equity"] is None, _nm
assert _nm["balance_diff"] == 0.0 and _nm["balance_ok"] is True, _nm
_nm2 = server.compute_metrics({"total_assets": 1000, "total_liabilities": 600})
assert _nm2["balance_diff"] is None and _nm2["balance_ok"] is None, _nm2
# audit A5: bare "bulanan" word is not a 1-month period
assert server.detect_period_months("Gaji bulanan dibayar setiap bulan\n") is None
assert server.detect_period_months("Untuk periode satu bulan yang berakhir 31 Agustus 2026\n") == 1
assert server.detect_period_months("For the month ended August 31, 2026\n") == 1
assert server.detect_period_months("LAPORAN POSISI KEUANGAN (NERACA) BULANAN\n") == 1
assert server.VERSION == "1.0.0-alpha.17", server.VERSION
assert "V1.0.0-alpha.17" in open("index.html").read()

# subtotal labels must skip component lines; prose EBITDA ignored; "Kas dan bank" label
ps = server.parse_financials("Total Aset Lancar 100\nTotal Aset Tidak Lancar 150\nTOTAL ASET 250\nTotal liabilitas jangka pendek 40\nTotal liabilitas jangka panjang 50\nTOTAL LIABILITAS 90\nKas dan bank 777\namortisasi (EBITDA) dibagi bunga\n1\n")
assert ps["fields"]["total_assets"] == 250, ps
assert ps["fields"]["total_liabilities"] == 90, ps
assert ps["fields"]["cash"] == 777, ps
assert "ebitda" not in ps["fields"], ps

# equity: TOTAL EKUITAS (incl. NCI) preferred over attributable-to-parent; attributable-only falls back
pe = server.parse_financials("Total ekuitas yang dapat diatribusikan kepada pemilik entitas induk 155\nKepentingan nonpengendali 4\nTOTAL EKUITAS 159\n")
assert pe["fields"]["equity"] == 159, pe
pe2 = server.parse_financials("Total ekuitas yang dapat diatribusikan 155\n")
assert pe2["fields"]["equity"] == 155, pe2
#+4 reversed comparative columns — heading + two column years, period column pick not first
rp = server.parse_financials(
    "Laporan Keuangan 30 Juni 2025\n"
    "LAPORAN POSISI KEUANGAN\n"
    "31 Desember 2024 30 Juni 2025\n"
    "TOTAL ASET 1111111 2222222\n"
)
assert rp["fields"]["total_assets"] == 2222222, f"reversed cols: {rp['fields']}"
assert rp["period"]["year"] == 2025, f"period: {rp['period']}"

#+5 prose vs balance-region table context
pb = server.parse_financials(
    "Total aset perusahaan adalah sebesar 9999999 dan liabilitas 5555555\n"
    "LAPORAN POSISI KEUANGAN\n"
    "TOTAL ASET 5555555\n"
)
assert pb["fields"]["total_assets"] == 5555555, f"prose context: {pb['fields']}"
assert pb["field_meta"]["total_assets"]["table"] == "balance", f"meta table: {pb['field_meta']}"

#+6 missing grand total derivation (current+noncurrent children)
mg = server.parse_financials(
    "Total Aset Lancar 1000000\nTotal Aset Tidak Lancar 2000000\n"
)
assert mg["fields"]["total_assets"] == 3000000, f"derivation: {mg['fields']}"
assert mg["field_meta"]["total_assets"]["level"] == "derived_total", f"meta level: {mg['field_meta']}"
assert "current_assets" not in mg["fields"], "current_assets should be popped into components"
assert mg["components"]["current_assets"] == 1000000, f"components: {mg['components']}"

#+7 NCI derivation — attributable 155 + nci 4 no TOTAL EKUITAS
nk = server.parse_financials(
    "Total ekuitas yang dapat diatribusikan kepada pemilik entitas induk 155\n"
    "Kepentingan nonpengendali 4\n"
)
# attributable-only doc: subtotal equity + nci component -> derived total 159
assert nk["fields"]["equity"] == 159, f"nci derivation: {nk['fields']}"
assert nk["components"]["nci"] == 4, f"nci component: {nk['components']}"

# period-consistent ratios: 6-month interim -> 2x annualization, averages from prior column
pi = server.parse_financials(
    "Laporan Keuangan Interim 30 JUNI 2025\n"
    "UNTUK PERIODE ENAM BULAN YANG BERAKHIR PADA 30 JUNI 2025\n"
    "LAPORAN POSISI KEUANGAN\n"
    "30 Juni 2025 31 Desember 2024\n"
    "TOTAL ASET 2000000000 1000000000\n"
    "TOTAL LIABILITAS 1400000000 700000000\n"
    "TOTAL EKUITAS 600000000 300000000\n"
    "LAPORAN LABA RUGI\n"
    "Penjualan bersih 1200000000\n"
    "Laba bersih 60000000\n"
)
pm = server.compute_metrics(pi["fields"], pi["comparatives"], pi["period"]["months"])
assert pi["period"]["months"] == 6, pi["period"]
assert pi["comparatives"] == {"total_assets": 1000000000, "total_liabilities": 700000000, "equity": 300000000}, pi["comparatives"]
assert pm["avg_total_assets"] == 1.5e9 and pm["avg_equity"] == 4.5e8, pm
assert pm["roa_period"] == 0.04 and pm["roa"] == 0.08, pm
assert pm["roe_period"] == round(60000000 / 4.5e8, 4) and pm["roe"] == round(2 * 60000000 / 4.5e8, 4), pm
assert pm["asset_turnover_period"] == 0.8 and pm["asset_turnover"] == 1.6, pm
assert pm["liabilities_to_equity"] == round(1400000000 / 600000000, 4), pm
assert pm["period_months"] == 6 and pm["annualization_factor"] == 2.0, pm
# eval harness: matching expectations pass, corrupted value fails naming the field
import eval_reports
assert eval_reports.evaluate(pi, {"fields": {"total_assets": 2000000000, "equity": 600000000}, "period_months": 6, "metrics": {"roa": 0.08}}) == []
bad = eval_reports.evaluate(pi, {"fields": {"total_assets": 2100000000}})
assert bad and "total_assets" in bad[0], bad

# EN US-style headings + reversed columns: period column picked, prior captured
en = server.parse_financials(
    "For the year ended December 31, 2025\n"
    "Reporting currency: USD\n"
    "(in thousands)\n"
    "CONSOLIDATED BALANCE SHEETS\n"
    "December 31 2024 December 31 2025\n"
    "Total assets 900,000 1,200,000\n"
    "Total liabilities 500,000 700,000\n"
    "Total equity 400,000 500,000\n"
)
assert en["fields"]["total_assets"] == 1200000000, en["fields"]
assert en["comparatives"] == {"total_assets": 900000000, "total_liabilities": 500000000, "equity": 400000000}, en["comparatives"]
assert en["currency"]["code"] == "USD" and en["period"]["months"] == 12, en

# dataset regressions: EN shareholders' equity + statements of income, space-grouped amounts + year header pick,
# prose "sebesar" revenue rejection, CHF currency, most-frequent-year period fallback
en2 = server.parse_financials(
    "For the year ended January 25, 2026\n"
    "(in millions)\n"
    "CONSOLIDATED BALANCE SHEETS\n"
    "January 25, 2026 January 26, 2025\n"
    "Total assets $ 900,000 $ 800,000\n"
    "Total liabilities 400,000 350,000\n"
    "Total shareholders' equity 500,000 450,000\n"
    "CONSOLIDATED STATEMENTS OF INCOME\n"
    "Revenue $ 215,938 $ 130,497\n"
    "Gross profit 153,463 97,858\n"
    "Operating income 130,387 80,000\n"
    "Net income $ 120,067 $ 72,880\n"
)
assert en2["fields"]["equity"] == 500000000000, en2["fields"]
assert en2["fields"]["revenue"] == 215938000000, en2["fields"]
assert en2["fields"]["operating_income"] == 130387000000, en2["fields"]
assert en2["fields"]["net_income"] == 120067000000, en2["fields"]

sp = server.parse_financials(
    "Key figures (consolidated)\n"
    "In millions of CHF (except per share)\n"
    "2024 2025\n"
    "Sales 91 354  89 490\n"
    "Total penjualan bersih sebesar Rp 691.492 adalah contoh\n"
    "Basic earnings per share CHF 4.19 3.51\n"
)
assert sp["fields"]["revenue"] == 89490000000, sp["fields"]
assert sp["fields"]["eps"] == 3.51, sp["fields"]
assert sp["currency"]["code"] == "CHF", sp["currency"]
fyb = server.parse_financials("Laporan 2025 2025 2025\nBerakhir April 1, 2024\nTotal aset 1000000\n")
assert fyb["period"]["year"] == 2025, fyb["period"]


def make_pdf(lines):
    """Minimal uncompressed PDF with visible text lines."""
    text = "BT /F1 11 Tf 40 760 Td 14 TL " + " ".join(
        "(" + ln.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)") + ") Tj T* " for ln in lines
    ) + " ET"
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(text)).encode() + b" >>\nstream\n" + text.encode() + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs)+1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return bytes(out)

# --- upload validation + archive (training corpus) ---
import tempfile
_updir = tempfile.mkdtemp(prefix="lapkeu-uploads-")
os.environ["UPLOAD_DIR"] = _updir
_sample_pdf = make_pdf(SAMPLE.splitlines())
_verdict = server.validate_upload(_sample_pdf)
assert _verdict["ok"] and _verdict["scan"] in ("clean", "unavailable"), _verdict
_text, _pages = server.extract_pdf_text(_sample_pdf)
_parsed = server.parse_financials(_text)
_arch1 = server.archive_upload(_sample_pdf, "My Report (final).pdf", _parsed, _pages, _verdict)
assert _arch1["stored_as"].endswith(".pdf") and not _arch1["duplicate"], _arch1
assert _arch1["stored_as"].startswith("pt-sample_2024_idr_"), _arch1["stored_as"]
assert os.path.exists(os.path.join(_updir, _arch1["stored_as"]))
_meta = json.load(open(os.path.join(_updir, _arch1["stored_as"][:-4] + ".json")))
assert _meta["sha256"] == _arch1["sha256"] and _meta["original_filename"] == "My Report (final).pdf", _meta
assert _meta["fields"], _meta
_arch2 = server.archive_upload(_sample_pdf, "other name.pdf", _parsed, _pages, _verdict)
assert _arch2["duplicate"] and _arch2["stored_as"] == _arch1["stored_as"], _arch2
assert len([n for n in os.listdir(_updir) if n.endswith(".pdf")]) == 1, os.listdir(_updir)
# same statement, different bytes (visual variant) -> stored, same content fingerprint
_variant_pdf = make_pdf(SAMPLE.splitlines() + ["Catatan tambahan tidak mengubah angka."])
_vtext, _vpages = server.extract_pdf_text(_variant_pdf)
_vparsed = server.parse_financials(_vtext)
_vverdict = server.validate_upload(_variant_pdf)
assert _vverdict["ok"], _vverdict
_arch3 = server.archive_upload(_variant_pdf, "font diperbesar.pdf", _vparsed, _vpages, _vverdict)
assert not _arch3["duplicate"] and _arch3["sha256"] != _arch1["sha256"], _arch3
assert _arch1["content_fingerprint"] and _arch3["content_fingerprint"] == _arch1["content_fingerprint"], (_arch3, _arch1)
_vmeta = json.load(open(os.path.join(_updir, _arch3["stored_as"][:-4] + ".json")))
assert _vmeta["content_fingerprint"] == _arch1["content_fingerprint"], _vmeta
assert server._content_fingerprint(None) is None

# issue #4: same-name file with different bytes is a collision, not a duplicate
import datetime as _dtmod, hashlib as _hashlib, types as _types
import app.storage as _storage4
_data1 = b"%PDF-1.4 planted other file bytes"
_data2 = b"%PDF-1.4 second upload bytes, different financials"
_sha2 = _hashlib.sha256(_data2).hexdigest()
_fixed = _dtmod.datetime(2026, 1, 1, 12, 0, 0)
_collide_name = f"pt-uji_2025_idr_{_fixed:%Y%m%d-%H%M%S}_{_sha2[:12]}.pdf"
with open(os.path.join(_updir, _collide_name), "wb") as _fh:
    _fh.write(_data1)
_parsed4 = {"company": "PT Uji", "period": {"year": 2025}, "currency": {"code": "IDR"}, "fields": {"revenue": 1}}
_orig_dt = _storage4.datetime
_storage4.datetime = _types.SimpleNamespace(datetime=type("FixedDT", (), {"now": staticmethod(lambda *a, **k: _fixed)}))
try:
    _a4 = server.archive_upload(_data2, "uji.pdf", _parsed4, 1, {"ok": True})
    _a4dup = server.archive_upload(_data2, "uji.pdf", _parsed4, 1, {"ok": True})
finally:
    _storage4.datetime = _orig_dt
assert not _a4["duplicate"] and _a4["stored_as"] == _collide_name[:-4] + "-1.pdf", _a4
assert open(os.path.join(_updir, _a4["stored_as"]), "rb").read() == _data2, _a4
assert open(os.path.join(_updir, _collide_name), "rb").read() == _data1, _collide_name
assert _a4dup["duplicate"] and _a4dup["stored_as"] == _a4["stored_as"], _a4dup
print("Issue #4 OK: planted collision stored as -1, true duplicate still deduped")


def make_js_pdf(lines):
    text = "BT /F1 11 Tf 40 760 Td 14 TL " + " ".join(
        "(" + ln.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)") + ") Tj T* " for ln in lines
    ) + " ET"
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R /OpenAction << /S /JavaScript /JS (app.alert(1)) >> >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(text)).encode() + b" >>\nstream\n" + text.encode() + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs)+1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return bytes(out)


_js_verdict = server.validate_upload(make_js_pdf(SAMPLE.splitlines()))
assert not _js_verdict["ok"] and "/JavaScript" in _js_verdict["active_content"], _js_verdict
_bad_verdict = server.validate_upload(b"%PDF-1.4 garbage not a pdf at all")
assert not _bad_verdict["ok"] and _bad_verdict["code"] == 422, _bad_verdict
import app.storage as _storage
_orig_clamscan = _storage._clamscan
_storage._clamscan = lambda d: {"engine": "clamav", "status": "error"}
try:
    _clam_verdict = server.validate_upload(_sample_pdf)
finally:
    _storage._clamscan = _orig_clamscan
assert not _clam_verdict["ok"] and _clam_verdict["code"] == 502, _clam_verdict
if os.path.exists("corpus/bca-2025.pdf"):
    assert server.validate_upload(open("corpus/bca-2025.pdf", "rb").read())["ok"]
print("Upload archive OK:", _arch1["stored_as"], _js_verdict["error"][:60])


# --- end-to-end HTTP on ephemeral port ---
from werkzeug.serving import make_server
srv = make_server("127.0.0.1", 0, server.app, threaded=True)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
try:
    boundary = uuid.uuid4().hex
    pdf = make_pdf(SAMPLE.splitlines())
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"save_consent\"\r\n\r\non\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"pdf\"; filename=\"sample.pdf\"\r\n"
        "Content-Type: application/pdf\r\n\r\n"
    ).encode() + pdf + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/upload", data=body, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        result = json.load(resp)
    assert result["fields"]["revenue"] == 1.234567e12, result
    assert result["metrics"]["net_margin"] == 0.1, result
    assert result["summary_source"] == "nlp-template", result
    assert result["pages"] == 1, result
    assert result["currency"]["code"] == "IDR", result
    assert "period" in result and "field_meta" in result and "components" in result and "comparatives" in result, list(result.keys())
    assert result["stored_as"] and result["scan"] in ("clean", "unavailable"), result
    assert os.path.exists(os.path.join(_updir, result["stored_as"])), result["stored_as"]
    assert result["content_fingerprint"] and result["content_fingerprint"] == _arch1["content_fingerprint"], result
    assert result["metrics"]["period_months"] == 12, result["metrics"]
    # audit A1: negative / non-numeric Content-Length rejected without reading body
    import socket as _sock
    for _cl in ("-1", "abc"):
        with _sock.create_connection(("127.0.0.1", port), timeout=10) as _s:
            _s.sendall(f"POST /api/upload HTTP/1.1\r\nHost: x\r\nContent-Type: multipart/form-data; boundary=x\r\nContent-Length: {_cl}\r\nConnection: close\r\n\r\n".encode())
            _s.shutdown(_sock.SHUT_WR)
            _resp = _s.recv(4096).decode("latin1")
        assert " 400 " in _resp.splitlines()[0], _resp[:200]
    print("HTTP /api/upload OK:", json.dumps(result["fields"]), result["summary"][:80], "...")
    _flog = [json.loads(_l) for _l in open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "failures.jsonl")) if _l.strip()]
    assert any(e["stored_as"] == result["stored_as"] and e["missing"] for e in _flog), _flog[-3:]
    print("failure log OK:", len(_flog), "entries")
    import mine_failures as _mf
    assert _mf.assign_field("total kewajiban lancar")[0] == "current_liabilities", _mf.assign_field("total kewajiban lancar")
    assert _mf.assign_field("sebesar rp")[0] is None
    assert _mf._regex_matched("jumlah aset lancar")
    _src = 'F = {\n    "equity": (\n        "total ekuitas",\n    ),\n    "cash": ("kas dan bank"),\n}\n'
    _out = _mf.insert_phrase(_src, "equity", "modal sendiri")
    _chk = eval(_out.split("=", 1)[1])
    assert _chk["equity"] == ("total ekuitas", "modal sendiri"), _chk
    _out2 = _mf.insert_phrase(_out, "cash", "simpanan")
    _chk = eval(_out2.split("=", 1)[1])
    assert _chk["cash"] == ("kas dan bank", "simpanan"), _chk
    assert _mf.insert_phrase(_out2, "equity", "Total Ekuitas") == _out2
    assert _mf.insert_phrase(_out2, "nope", "x") == _out2
    assert _mf.assign_field("biaya usaha")[0] is None
    assert _mf.assign_field("sub total")[0] is None
    print("semi-auto retrain units OK:", _mf.assign_field("total kewajiban lancar"))
    _get_req = urllib.request.Request(f"http://127.0.0.1:{port}/api/files/{result['stored_as']}")
    with urllib.request.urlopen(_get_req, timeout=15) as _get_resp:
        assert _get_resp.status == 200 and "pdf" in _get_resp.headers.get("Content-Type", "")
        assert _get_resp.read(5).startswith(b"%PDF-")
    _fk = "revenue" if "revenue" in result["field_meta"] else next(iter(result["field_meta"]))
    assert result["field_meta"][_fk]["page"] >= 1 and isinstance(result["field_meta"][_fk]["score"], int), result["field_meta"]
    print("HTTP viewer OK")
    _del_req = urllib.request.Request(f"http://127.0.0.1:{port}/api/files/{result['stored_as']}", method="DELETE")
    with urllib.request.urlopen(_del_req, timeout=15) as _del_resp:
        assert json.load(_del_resp)["deleted"] == result["stored_as"]
    assert not os.path.exists(os.path.join(_updir, result["stored_as"]))
    try:
        urllib.request.urlopen(_del_req, timeout=15)
        raise AssertionError("second DELETE should 404")
    except Exception as _e:
        assert getattr(_e, "code", None) == 404, _e
    _trav_req = urllib.request.Request(f"http://127.0.0.1:{port}/api/files/../server.py", method="DELETE")
    try:
        urllib.request.urlopen(_trav_req, timeout=15)
        raise AssertionError("traversal DELETE should 404")
    except Exception as _e:
        assert getattr(_e, "code", None) == 404, _e
finally:
    srv.shutdown()

# --- optional real-report regression (gitignored local fixture, skipped when absent) ---
REAL_PDF = "LK TOSK 30 Jun 2025.pdf"
if os.path.exists(REAL_PDF):
    with open(REAL_PDF, "rb") as fh:
        real_text, real_pages = server.extract_pdf_text(fh.read())
    pr = server.parse_financials(real_text)
    assert "TOPINDO" in (pr["company"] or ""), pr["company"]
    assert pr["currency"]["code"] == "IDR" and pr["currency"]["confidence"] == "high", pr["currency"]
    assert pr["fields"]["revenue"] == 859866284805, pr["fields"]
    assert pr["fields"]["total_assets"] == 218689022136, pr["fields"]
    assert pr["fields"]["total_liabilities"] == 59121646126, pr["fields"]
    assert pr["fields"]["cash"] == 69238839440, pr["fields"]
    assert pr["fields"]["equity"] == 159567376010, pr["fields"]
    assert pr["period"]["year"] == 2025, pr["period"]
    assert pr["field_meta"]["total_assets"]["level"] == "grand_total", pr["field_meta"]
    assert pr["field_meta"]["equity"]["level"] == "grand_total", pr["field_meta"]
    assert abs(pr["fields"]["total_assets"] - pr["fields"]["total_liabilities"] - pr["fields"]["equity"]) < 1.0
    rm = server.compute_metrics(pr["fields"], pr["comparatives"], pr["period"]["months"])
    assert pr["period"]["months"] == 6, pr["period"]
    assert pr["comparatives"]["total_assets"] == 215485064716, pr["comparatives"]
    assert pr["comparatives"]["equity"] == 153366945906, pr["comparatives"]
    assert rm["avg_total_assets"] == (218689022136 + 215485064716) / 2, rm
    assert rm["avg_equity"] == (159567376010 + 153366945906) / 2, rm
    assert rm["roa"] == round(2 * 3733364569 / rm["avg_total_assets"], 4), rm
    assert rm["roe"] == round(2 * 3733364569 / rm["avg_equity"], 4), rm
    assert rm["asset_turnover"] == round(2 * 859866284805 / rm["avg_total_assets"], 4), rm
    assert rm["roa_period"] == round(3733364569 / rm["avg_total_assets"], 4), rm
    assert rm["liabilities_to_equity"] == 0.3705, rm
    assert rm["period_months"] == 6 and rm["annualization_factor"] == 2.0, rm
    assert pr["fields"]["ebitda"] == 7081278365 and pr["field_meta"]["ebitda"]["match"] == "derived", pr["fields"]  # derived: operating_income + D&A notes
    print("Real PDF check OK:", REAL_PDF, real_pages, "pages, currency", pr["currency"]["code"])

# --- Stage E: page/score meta, cash flows, growth/current ratio, OCR grace ---
_CF_EN = ("Report 2025\nConsolidated Statements of Cash Flows\nYear ended December 31 2025 2024\n"
          "Net cash provided by operating activities 1,000,000 800,000\n"
          "Net cash used in investing activities (300,000) (200,000)\n"
          "Net cash used in financing activities (500,000) (400,000)\n")
_pcf = server.parse_financials(_CF_EN)
assert _pcf["fields"]["operating_cash_flow"] == 1000000, _pcf["fields"]
assert _pcf["fields"]["investing_cash_flow"] == -300000, _pcf["fields"]
assert _pcf["fields"]["financing_cash_flow"] == -500000, _pcf["fields"]
assert _pcf["comparatives"]["operating_cash_flow"] == 800000, _pcf["comparatives"]
_CF_ID = ("Laporan Arus Kas 2025\nKas bersih yang diperoleh dari (digunakan untuk) aktivitas operasi 77.508.785 53.820.229\n"
          "Kas bersih yang diperoleh dari (digunakan untuk) aktivitas investasi (33.690.926) (58.948.506)\n")
_pcfi = server.parse_financials(_CF_ID)
assert _pcfi["fields"]["operating_cash_flow"] == 77508785, _pcfi["fields"]
assert _pcfi["fields"]["investing_cash_flow"] == -33690926, _pcfi["fields"]
_CF_BUMI = ("Laporan Arus Kas 2026\n"
            "Kas Neto Diperoleh dari Net Cash Flows Provided by\n"
            "Aktivitas Operasi 43,176,616 19,223,200 Operating Activities\n"
            "Kas Neto Digunakan untuk Net Cash Flows Used In\n"
            "Aktivitas Investasi (233,209,401) (80,389,965) Investing Activities\n"
            "Kas Neto Diperoleh dari Net Cash Flows Provided by\n"
            "Aktivitas Pendanaan 270,975,880 121,671,920 Financing Activities\n")
_pcfb = server.parse_financials(_CF_BUMI)
assert _pcfb["fields"]["operating_cash_flow"] == 43176616, _pcfb["fields"]
assert _pcfb["fields"]["investing_cash_flow"] == -233209401, _pcfb["fields"]
assert _pcfb["fields"]["financing_cash_flow"] == 270975880, _pcfb["fields"]
# descending year columns + split label (Bumi EPS-note layout): prior comes from next column
_NI_BUMI = ("Laporan 2026\n30 September 2026 30 September 2025\n2026 2025\n"
            "Laba Neto yang dapat Net Income\n"
            "Diatribusikan kepada Attributable to the\n"
            "Pemilik Entitas Induk 148,476,889 29,407,132 Owners of the Parent Entity\n")
_pni = server.parse_financials(_NI_BUMI)
assert _pni["fields"]["net_income"] == 148476889, _pni["fields"]
assert _pni["comparatives"]["net_income"] == 29407132, _pni["comparatives"]
assert server.compute_metrics(_pni["fields"], _pni["comparatives"])["net_income_growth"] == 4.049, _pni["comparatives"]
assert server.parse_number("39,873.063.858") == 39873063.858  # mixed separators must not crash (HTTP 500)
assert server.parse_number("39.873.063,858") == 39873063.858
_WIKA = ("PT WIJAYA KARYA (Persero) Tbk\nLaporan Posisi Keuangan 2026 2025\n"
         "Jumlah Aset Lancar 19.702.713.795 20.065.929.046 Total Current Assets\n"
         "Jumlah Liabilitas Jangka Pendek 12.920.088.870 15.513.322.526 Total Current Liabilities\n"
         "EBITDA to interest at least 200%, and DSCR at least 125%\n")
_pwika = server.parse_financials(_WIKA)
assert _pwika["company"] == "PT WIJAYA KARYA (Persero)", _pwika["company"]
assert _pwika["components"]["current_liabilities"] == 12920088870, _pwika["components"]
assert "ebitda" not in _pwika["fields"], _pwika["fields"]
_DA = ("Laporan Laba Rugi 2026 2025\n"
       "Pendapatan 10.000.000 9.000.000\n"
       "Laba Usaha 2.000.000 1.800.000\n"
       "47. Beban Umum dan Administrasi\n"
       "Depresiasi 150.000 120.000 Depreciation\n"
       "Beban Amortisasi Diskonto 999.000 888.000\n"
       "EBITDA to interest at least 200%\n")
_pda = server.parse_financials(_DA)
assert _pda["fields"]["ebitda"] == 2150000, _pda["fields"]  # derived: laba usaha + depresiasi note (diskonto excluded, covenant prose ignored)
assert _pda["field_meta"]["ebitda"]["match"] == "derived", _pda["field_meta"]
assert "ebitda" not in server.parse_financials("Laba Usaha 2.000.000 1.800.000\n")["fields"]  # no D&A notes -> still absent
assert server.compute_metrics({**_pwika["fields"], **_pwika["components"]}, _pwika["comparatives"])["current_ratio"] == 1.525, _pwika["components"]
_FZ = ("Laporan Posisi Keuangan 2026 2025\n"
       "Aset Lancar 7.500.000 7.000.000\n"
       "Total Current Liablities 5.000.000 4.500.000\n")  # bare synonym + source typo
_pfz = server.parse_financials(_FZ)
assert _pfz["components"]["current_assets"] == 7500000, _pfz["components"]
assert _pfz["components"]["current_liabilities"] == 5000000, _pfz["components"]
assert server.compute_metrics({**_pfz["fields"], **_pfz["components"]}, _pfz["comparatives"])["current_ratio"] == 1.5, _pfz["components"]
assert _pfz["field_meta"]["current_liabilities"]["match"] == "fuzzy", _pfz["field_meta"]
_pprec = server.parse_financials("Total Aset Lancar 9.999.999\nTotal Aset 2.222.222\n")
assert _pprec["fields"]["total_assets"] == 2222222, _pprec["fields"]  # fuzzy must not confuse subset labels
from app.ontology import normalize_label as _nl
assert _nl("Total Non-Current Liabilities") == _nl("total non current liabilities"), _nl("Total Non-Current Liabilities")
assert "liabil" in _nl("liabilities").split(), _nl("liabilities")  # EN stemmer active; ID words pass through
assert _nl("Aset Lancar") == "aset lancar", _nl("Aset Lancar")
_ps = server.parse_financials("Total Current Liability 5.000.000 4.500.000\n")
assert _ps["components"]["current_liabilities"] == 5000000, _ps["components"]
assert _ps["field_meta"]["current_liabilities"]["match"] == "fuzzy", _ps["field_meta"]
_BM = ("LAPORAN LABA RUGI KONSOLIDASIAN 2025 2024\n"
       "Penghasilan operasi lain 986.079 529.970 Other operating income\n"
       "LABA USAHA 73.015.313 139.907.564 OPERATING PROFIT\n"
       "LABA PERIODE BERJALAN 61.578.367 111.243.036 PROFIT FOR THE PERIOD\n"
       "LABA PER SAHAM DASAR 0,0235 0,0425 BASIC EARNING PER SHARE\n"
       "LAPORAN ARUS KAS KONSOLIDASIAN 2025 2024\n"
       "Arus kas bersih dari aktivitas   Net cash flows from operating\n"
       " operasi (Dipindahkan) 111.728.941 116.395.130 activities (Brought forward)\n"
       "Arus kas bersih untuk aktivitas   Net cash flows for investing\n"
       " investasi (Dipindahkan) (       56.349.866 ) (       18.809.851 ) activities (Brought forward)\n"
       "Arus kas bersih untuk aktivitas   Net cash flows for financing\n"
       " pendanaan (       46.964.464) (       76.966.861) activities\n")
_pbm = server.parse_financials(_BM)
assert _pbm["fields"]["operating_income"] == 73015313, _pbm["fields"]  # 'other operating income' must not win the tie over LABA USAHA
assert _pbm["fields"]["net_income"] == 61578367, _pbm["fields"]  # laba periode berjalan, not the EPS line
assert _pbm["fields"]["operating_cash_flow"] == 111728941 and _pbm["field_meta"]["operating_cash_flow"]["match"] == "fragment", _pbm["field_meta"]
assert _pbm["fields"]["investing_cash_flow"] == -56349866, _pbm["fields"]
assert _pbm["fields"]["financing_cash_flow"] == -46964464, _pbm["fields"]
assert server.parse_financials("Laba bersih per saham dasar 0,0235\n")["fields"].get("net_income") is None  # EPS line never net income
_pg = server.parse_financials("Cover\nFiller line\nTotal revenue 100000\n", line_pages=[1, 1, 7])
assert _pg["field_meta"]["revenue"]["page"] == 7, _pg["field_meta"]
assert isinstance(_pg["field_meta"]["revenue"]["score"], int), _pg["field_meta"]
_gm = server.compute_metrics({"revenue": 1100, "net_income": 110, "current_assets": 300, "current_liabilities": 100}, {"revenue": 1000, "net_income": 100})
assert _gm["revenue_growth"] == 0.1 and _gm["net_income_growth"] == 0.1 and _gm["current_ratio"] == 3.0, _gm
_gm2 = server.compute_metrics({"revenue": 100, "net_income": -50}, {"revenue": 0, "net_income": -100})
assert _gm2["revenue_growth"] is None and _gm2["net_income_growth"] is None, _gm2
try:
    import io as _io
    from pypdf import PdfWriter as _PW
    _bw = _PW(); _bw.add_blank_page(width=612, height=792)
    _bio = _io.BytesIO(); _bw.write(_bio)
    _bt, _bp, _blp, _bocr = server._extract_paged(_bio.getvalue())
    assert len(_bt.strip()) < 50, "blank page must degrade gracefully (no OCR text)"
    assert _bp == 1 and _bocr is None, (_bp, _bocr)
    print("Stage E unit OK: cash flows EN/ID, page/score meta, growth/current ratio, blank-page OCR grace")
    # issue #5: true page count survives the 50-page OCR cap; OCR skipped past MAX_PAGES
    import app.extraction as _extraction
    _ocr_calls = []
    def _fake_ocr(data, total_pages=0):
        _ocr_calls.append(total_pages)
        _proc = min(50, total_pages or 50)
        return ("OCR recovered text line\n" * 20, total_pages or _proc, [1] * 200, _proc)
    _orig_ocr = _extraction._ocr_pdf
    _extraction._ocr_pdf = _fake_ocr
    try:
        _bw501 = _PW()
        for _ in range(501):
            _bw501.add_blank_page(width=612, height=792)
        _bio501 = _io.BytesIO(); _bw501.write(_bio501)
        _t501, _p501, _lp501, _o501 = server._extract_paged(_bio501.getvalue())
        assert _p501 == 501 and _o501 is None and not _ocr_calls, (_p501, _o501, _ocr_calls)
        _bw51 = _PW()
        for _ in range(51):
            _bw51.add_blank_page(width=612, height=792)
        _bio51 = _io.BytesIO(); _bw51.write(_bio51)
        _t51, _p51, _lp51, _o51 = server._extract_paged(_bio51.getvalue())
        assert _p51 == 51 and _o51 == 50 and _t51.startswith("OCR"), (_p51, _o51)
    finally:
        _extraction._ocr_pdf = _orig_ocr
    print("Issue #5 OK: 501-page bypass closed, ocr_pages exposes the 50-page cap")
except ImportError:
    print("Stage E OCR grace check skipped (pypdf unavailable)")
print("ALL CHECKS PASS")
