#!/usr/bin/env python3
"""
駅データ.jp の CSV (stationYYYYMMDDfree.csv) または 簡易CSV (駅名,緯度,経度[,都道府県コード]) から
関東1都6県(または全国・指定都県)の駅座標データを抽出し、コンパクトJSON化・HTML埋め込みを行うスクリプト。

使い方例:
  1. 関東1都6県のJSONだけ出力（アプリの「ハコ」タブから読み込み）
     python3 embed_kanto_stations.py station20250101free.csv -o stations_kanto.json

  2. HTML本体に直接埋め込んだ単体ファイルを作成
     python3 embed_kanto_stations.py station20250101free.csv --embed jr_timetable.html -o jr_timetable_kanto.html

  3. 全国すべての駅を出力
     python3 embed_kanto_stations.py station20250101free.csv --region all -o stations_all.json

  4. 特定都県のみ指定（例: 東京13・神奈川14のみ）
     python3 embed_kanto_stations.py station20250101free.csv --prefs 13,14 -o stations_tk_kn.json
"""

import argparse
import csv
import json
import math
import os
import re
import sys

KANTO_PREFS = {8, 9, 10, 11, 12, 13, 14}  # 茨城・栃木・群馬・埼玉・千葉・東京・神奈川
PREF_NAMES = {
    8: "茨城", 9: "栃木", 10: "群馬", 11: "埼玉",
    12: "千葉", 13: "東京", 14: "神奈川"
}

EMBED_START = "/* __EMBEDDED_STATIONS_START__ */"
EMBED_END = "/* __EMBEDDED_STATIONS_END__ */"


def normalize_name(name: str) -> str:
    s = name.strip()
    s = re.sub(r"[（(][^）)]*[）)]", "", s)
    s = s.replace("　", "").replace(" ", "")
    s = s.replace("ヶ", "ケ").replace("ヵ", "ケ")
    return s


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def read_text_auto(path: str, encoding: str) -> str:
    if encoding != "auto":
        with open(path, "r", encoding=encoding, newline="") as f:
            return f.read()
    with open(path, "rb") as f:
        raw = f.read()
    for enc in ("utf-8-sig", "utf-8", "cp932", "shift_jis"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse_stations(csv_text: str, allowed_prefs, include_closed: bool, dedup_m: float):
    lines = csv_text.splitlines()
    if not lines:
        return []

    sample_reader = csv.reader(lines[:2])
    first_row = next(sample_reader, [])
    lower_cols = [c.strip().lower() for c in first_row]

    has_header = False
    mode = "simple"
    if "station_name" in lower_cols and "lat" in lower_cols and "lon" in lower_cols:
        has_header = True
        mode = "ekidata"
    elif any(k in first_row for k in ("駅名", "name", "lat", "緯度")):
        has_header = True
        mode = "named_simple"

    records = []
    if mode in ("ekidata", "named_simple"):
        reader = csv.DictReader(lines)
        for row in reader:
            row_l = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
            if mode == "ekidata":
                if not include_closed and row_l.get("e_status", "") not in ("", "0"):
                    continue
                name = row_l.get("station_name", "")
                lat_s = row_l.get("lat", "")
                lon_s = row_l.get("lon", "")
                pref_s = row_l.get("pref_cd", "")
                line_s = row_l.get("line_cd", "")
            else:
                name = row_l.get("駅名") or row_l.get("station_name") or row_l.get("name") or ""
                lat_s = row_l.get("緯度") or row_l.get("lat") or row_l.get("latitude") or ""
                lon_s = row_l.get("経度") or row_l.get("lon") or row_l.get("lng") or row_l.get("longitude") or ""
                pref_s = row_l.get("都道府県コード") or row_l.get("pref_cd") or row_l.get("pref") or ""
                line_s = row_l.get("路線コード") or row_l.get("line_cd") or row_l.get("line") or ""

            if not name or not lat_s or not lon_s:
                continue
            try:
                lat = round(float(lat_s), 6)
                lon = round(float(lon_s), 6)
            except ValueError:
                continue
            pref_cd = 0
            if pref_s:
                try:
                    pref_cd = int(pref_s)
                except ValueError:
                    pref_cd = 0
            if allowed_prefs is not None and pref_cd not in allowed_prefs:
                continue
            line_cd = line_s if line_s else ""
            records.append((name, lat, lon, pref_cd, line_cd))
    else:
        reader = csv.reader(lines)
        for row in reader:
            if len(row) < 3:
                continue
            name = row[0].strip()
            try:
                lat = round(float(row[1].strip()), 6)
                lon = round(float(row[2].strip()), 6)
            except ValueError:
                continue
            pref_cd = 0
            if len(row) >= 4 and row[3].strip().isdigit():
                pref_cd = int(row[3].strip())
            if allowed_prefs is not None and pref_cd != 0 and pref_cd not in allowed_prefs:
                continue
            line_cd = row[4].strip() if len(row) >= 5 else ""
            records.append((name, lat, lon, pref_cd, line_cd))

    if dedup_m > 0:
        kept = []
        by_norm = {}
        for name, lat, lon, pref_cd, line_cd in records:
            key = normalize_name(name)
            bucket = by_norm.setdefault(key, [])
            is_dup = False
            for _, blat, blon, bpref in bucket:
                if (bpref == pref_cd or pref_cd == 0 or bpref == 0) and haversine_m(lat, lon, blat, blon) <= dedup_m:
                    is_dup = True
                    break
            if not is_dup:
                bucket.append((name, lat, lon, pref_cd))
                kept.append([name, lat, lon, pref_cd, line_cd])
        return kept
    else:
        return [[n, la, lo, p, ln] for (n, la, lo, p, ln) in records]


def main():
    parser = argparse.ArgumentParser(description="駅座標CSVを抽出・JSON化またはHTML埋め込みします")
    parser.add_argument("csv_path", help="駅データ.jp CSV または 簡易CSV のパス")
    parser.add_argument("-o", "--output", default="stations_kanto.json", help="出力ファイルパス")
    parser.add_argument("--region", choices=("kanto", "all"), default="kanto", help="対象地域 (デフォルト: kanto)")
    parser.add_argument("--prefs", default="", help="カンマ区切りの都道府県コード指定 (例: 13,14)")
    parser.add_argument("--encoding", choices=("auto", "utf-8", "utf-8-sig", "cp932", "shift_jis"), default="auto")
    parser.add_argument("--include-closed", action="store_true", help="廃止・休止駅(e_status!=0)も含める")
    parser.add_argument("--dedup-meters", type=float, default=120.0, help="同名かつ指定距離(m)以内の重複を統合 (0で無効)")
    parser.add_argument("--embed", default="", help="埋め込み元の jr_timetable.html パス")
    args = parser.parse_args()

    if args.prefs.strip():
        allowed_prefs = {int(x.strip()) for x in args.prefs.split(",") if x.strip().isdigit()}
    elif args.region == "kanto":
        allowed_prefs = KANTO_PREFS
    else:
        allowed_prefs = None

    csv_text = read_text_auto(args.csv_path, args.encoding)
    stations = parse_stations(csv_text, allowed_prefs, args.include_closed, args.dedup_meters)
    print(f"抽出件数: {len(stations)} 駅")

    if allowed_prefs == KANTO_PREFS:
        counts = {}
        for s in stations:
            counts[s[3]] = counts.get(s[3], 0) + 1
        summary = ", ".join(f"{PREF_NAMES.get(p, p)}:{counts.get(p, 0)}" for p in sorted(KANTO_PREFS))
        print(f"都県内訳: {summary}")

    compact_json = json.dumps(stations, ensure_ascii=False, separators=(",", ":"))

    if args.embed:
        with open(args.embed, "r", encoding="utf-8") as f:
            html = f.read()
        if EMBED_START not in html or EMBED_END not in html:
            print("エラー: HTML内に埋め込みマーカーが見つかりませんでした。", file=sys.stderr)
            sys.exit(1)
        s_idx = html.index(EMBED_START) + len(EMBED_START)
        e_idx = html.index(EMBED_END)
        new_html = html[:s_idx] + f"\nwindow.EMBEDDED_STATIONS = {compact_json};\n" + html[e_idx:]
        out_path = args.output if args.output != "stations_kanto.json" else "jr_timetable_embedded.html"
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(new_html)
        size_kb = os.path.getsize(out_path) / 1024
        print(f"埋め込みHTMLを保存しました: {out_path} ({size_kb:.1f} KB)")
    else:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(compact_json)
        size_kb = os.path.getsize(args.output) / 1024
        print(f"JSONファイルを保存しました: {args.output} ({size_kb:.1f} KB)")


if __name__ == "__main__":
    main()
