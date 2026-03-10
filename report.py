"""
네이버 금융 리서치 — 당일 기업 리포트 자동 수집 + PDF 다운로드
=============================================================
실행:
  pip install requests beautifulsoup4 schedule

  python daily_report_scraper.py                       # 오늘 수집
  python daily_report_scraper.py --date 2026-03-10     # 특정 날짜 수집
  python daily_report_scraper.py --schedule            # 매일 08:00 자동 실행
  python daily_report_scraper.py --schedule --time 09:00
  python daily_report_scraper.py --query 2026-03-10    # DB 조회
  python daily_report_scraper.py --query all           # 전체 조회
"""

import argparse
import os
import re
import sqlite3
import time
from dataclasses import dataclass, asdict
from datetime import datetime, date
from pathlib import Path

import requests
from bs4 import BeautifulSoup


# ══════════════════════════════════════════════════
# 0. 설정
# ══════════════════════════════════════════════════

NAVER_URL = "https://finance.naver.com/research/company_list.naver"
DB_PATH   = "reports.db"
PDF_ROOT  = Path("pdfs")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9",
    "Referer": "https://finance.naver.com/",
}


# ══════════════════════════════════════════════════
# 1. 데이터 모델
# ══════════════════════════════════════════════════

@dataclass
class Report:
    stock_name:   str
    title:        str
    firm:         str
    analyst:      str
    report_date:  str        # YYYY-MM-DD
    pdf_url:      str
    local_path:   str = ""   # 다운로드 후 채워짐
    collected_at: str = ""


# ══════════════════════════════════════════════════
# 2. DB
# ══════════════════════════════════════════════════

def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS reports (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            stock_name   TEXT,
            title        TEXT,
            firm         TEXT,
            analyst      TEXT,
            report_date  TEXT,
            pdf_url      TEXT,
            local_path   TEXT,
            collected_at TEXT,
            UNIQUE(title, report_date, firm)
        )
    """)
    conn.commit()
    conn.close()


def upsert_report(r: Report):
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        INSERT INTO reports
            (stock_name, title, firm, analyst, report_date, pdf_url, local_path, collected_at)
        VALUES
            (:stock_name, :title, :firm, :analyst, :report_date, :pdf_url, :local_path, :collected_at)
        ON CONFLICT(title, report_date, firm) DO UPDATE SET
            local_path   = excluded.local_path,
            collected_at = excluded.collected_at
    """, asdict(r))
    conn.commit()
    conn.close()


def query_db(target_date: str = None) -> list:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    if target_date:
        rows = conn.execute(
            "SELECT * FROM reports WHERE report_date=? ORDER BY id DESC",
            (target_date,)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM reports ORDER BY report_date DESC, id DESC"
        ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ══════════════════════════════════════════════════
# 3. 크롤러
# ══════════════════════════════════════════════════
#
# 확인된 컬럼 구조 (0-index):
#   cols[0] = 종목명
#   cols[1] = 리포트 제목
#   cols[2] = 증권사
#   cols[3] = 애널리스트 + PDF a[href]
#   cols[4] = 날짜 (YY.MM.DD)
#   cols[5] = report_no (PDF URL 조합용 fallback)

def _parse_date(raw: str) -> str:
    """'26.03.10' → '2026-03-10'"""
    m = re.match(r"(\d{2})\.(\d{2})\.(\d{2})", raw.strip())
    return f"20{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else ""


def crawl_naver(target_date: str) -> list:
    print(f"\n[네이버] {target_date} 리포트 수집 중...")
    collected_at = datetime.now().isoformat(timespec="seconds")
    results = []

    resp = requests.get(NAVER_URL, headers=HEADERS, params={"page": 1}, timeout=10)
    resp.encoding = "euc-kr"
    soup = BeautifulSoup(resp.text, "html.parser")

    # tbody 없이 table.type_1 tr 직접 선택
    rows = soup.select("table.type_1 tr")
    if not rows:
        print("  [경고] 테이블을 찾을 수 없음")
        return []

    for row in rows:
        cols = row.select("td")
        if len(cols) < 5:
            continue

        report_date = _parse_date(cols[4].get_text(strip=True))
        if not report_date or report_date != target_date:
            continue

        # PDF URL: cols[3] a[href] 우선, 없으면 cols[5] report_no로 조합
        pdf_url = ""
        a_tag = cols[3].select_one("a[href]")
        if a_tag:
            href = a_tag["href"]
            pdf_url = href if href.startswith("http") else "https://finance.naver.com" + href
        elif len(cols) > 5:
            report_no = cols[5].get_text(strip=True)
            if report_no.isdigit():
                pdf_url = f"https://finance.naver.com/research/company_link.naver?report_no={report_no}&url="

        title = cols[1].get_text(strip=True)
        if not title:
            continue

        results.append(Report(
            stock_name=cols[0].get_text(strip=True),
            title=title,
            firm=cols[2].get_text(strip=True),
            analyst=cols[3].get_text(strip=True),
            report_date=report_date,
            pdf_url=pdf_url,
            collected_at=collected_at,
        ))

    print(f"  → {len(results)}건 수집")
    return results


# ══════════════════════════════════════════════════
# 4. PDF 다운로드
# ══════════════════════════════════════════════════

def _safe_name(text: str) -> str:
    return re.sub(r'[\\/:*?"<>|]', "_", text).strip()


def download_pdf(report: Report) -> str:
    """
    PDF 다운로드 후 로컬 경로 반환.
    저장 위치: pdfs/{날짜}/{종목명}_{증권사}_{제목앞30자}.pdf
    이미 있으면 재다운로드 생략.
    """
    if not report.pdf_url:
        print(f"    [스킵] PDF URL 없음")
        return ""

    folder = PDF_ROOT / report.report_date
    folder.mkdir(parents=True, exist_ok=True)

    filename = _safe_name(f"{report.stock_name}_{report.firm}_{report.title[:30]}") + ".pdf"
    dest = folder / filename

    if dest.exists():
        print(f"    [스킵] 이미 존재: {dest.name}")
        return str(dest)

    try:
        resp = requests.get(report.pdf_url, headers=HEADERS, timeout=30, stream=True)
        resp.raise_for_status()

        ct = resp.headers.get("Content-Type", "")
        if "pdf" not in ct.lower() and "octet-stream" not in ct.lower():
            print(f"    [경고] PDF 아닌 응답 ({ct})")
            return ""

        with open(dest, "wb") as f:
            for chunk in resp.iter_content(chunk_size=8192):
                f.write(chunk)

        size_kb = dest.stat().st_size // 1024
        print(f"    ✓ {dest.name}  ({size_kb} KB)")
        return str(dest)

    except requests.RequestException as e:
        print(f"    ✗ 실패: {e}")
        return ""


# ══════════════════════════════════════════════════
# 5. 파이프라인
# ══════════════════════════════════════════════════

def run_pipeline(target_date: str = None):
    if target_date is None:
        target_date = date.today().isoformat()

    print(f"\n{'═'*52}")
    print(f"  📊 네이버 기업 리포트 수집 — {target_date}")
    print(f"{'═'*52}")

    init_db()
    PDF_ROOT.mkdir(exist_ok=True)

    reports = crawl_naver(target_date)
    if not reports:
        print("수집된 리포트 없음. 종료.")
        return

    print(f"\n[PDF 다운로드 시작] {len(reports)}건")
    for i, r in enumerate(reports, 1):
        print(f"\n  ({i}/{len(reports)}) {r.stock_name} | {r.title[:40]}  [{r.firm}]")
        r.local_path = download_pdf(r)
        upsert_report(r)
        time.sleep(0.3)

    downloaded = sum(1 for r in reports if r.local_path)
    print(f"\n{'═'*52}")
    print(f"  ✅ 완료 — {target_date}")
    print(f"     수집:  {len(reports)}건")
    print(f"     PDF:   {downloaded}건  →  pdfs/{target_date}/")
    print(f"     DB:    {DB_PATH}")
    print(f"{'═'*52}\n")


# ══════════════════════════════════════════════════
# 6. 스케줄러
# ══════════════════════════════════════════════════

def run_scheduler(run_time: str = "08:00"):
    try:
        import schedule
    except ImportError:
        print("[오류] pip install schedule")
        return

    print(f"[스케줄러] 매일 {run_time} 자동 수집 (종료: Ctrl+C)")
    schedule.every().day.at(run_time).do(run_pipeline)
    run_pipeline()  # 시작 즉시 1회 실행

    while True:
        schedule.run_pending()
        time.sleep(30)


# ══════════════════════════════════════════════════
# 7. CLI
# ══════════════════════════════════════════════════

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="네이버 기업 리포트 수집기")
    parser.add_argument("--schedule", action="store_true", help="매일 자동 실행")
    parser.add_argument("--time",     default="08:00",     help="자동 실행 시각 (기본: 08:00)")
    parser.add_argument("--date",     default=None,        help="수집 날짜 YYYY-MM-DD (기본: 오늘)")
    parser.add_argument("--query",    default=None,        help="DB 조회: YYYY-MM-DD 또는 all")
    args = parser.parse_args()

    if args.query:
        init_db()
        rows = query_db(None if args.query == "all" else args.query)
        print(f"\n조회 결과: {len(rows)}건")
        for r in rows[:50]:
            pdf_mark = "✓" if r["local_path"] else "✗"
            print(
                f"  [{r['report_date']}] {r['stock_name']:8} | "
                f"{r['title'][:38]:38} | {r['firm']:10} | PDF:{pdf_mark}"
            )
    elif args.schedule:
        run_scheduler(args.time)
    else:
        run_pipeline(target_date="2026-03-09") #args.date