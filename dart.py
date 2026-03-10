"""
DART Open API helper
- Fetch disclosure list from /api/list.json
- Filter for 주요(major) 공시 using keyword matching on report/title fields

Usage:
- Set DART API key in environment variable DART_API_KEY
  e.g. (PowerShell): $env:DART_API_KEY = 'your_api_key'
- Run:
  python dart.py --bgn 20260101 --end 20260201 --out major.xlsx

Note: This is a conservative implementation that calls the generic list API and filters
by keywords likely to indicate major disclosures. Adjust keywords as needed.
"""

import os
import time
import requests
import pandas as pd
from typing import List, Optional

DART_BASE = "https://opendart.fss.or.kr/api"


def get_api_key() -> str:
    """Load API key from environment variable DART_API_KEY.
    Raises RuntimeError if not set.
    """
    key = os.environ.get("DART_API_KEY")
    if not key:
        raise RuntimeError("DART API key not found. Set environment variable DART_API_KEY.")
    return key


def fetch_disclosure_list(bgn_de: str, end_de: str, corp_code: Optional[str] = None,
                          page_count: int = 100, sleep: float = 0.3) -> pd.DataFrame:
    """Fetch disclosure list from DART between bgn_de and end_de (YYYYMMDD).

    Parameters:
    - bgn_de, end_de: date strings in YYYYMMDD format
    - corp_code: optional company code (corp_code from DART), if omitted, fetches all
    - page_count: number of items per page (max 100)
    - sleep: delay between page requests to avoid rate limits

    Returns a pandas.DataFrame with the combined items. If the API returns an error,
    a RuntimeError is raised with the API message.
    """
    key = get_api_key()
    all_items: List[dict] = []
    page_no = 1

    while True:
        params = {
            "crtfc_key": key,
            "bgn_de": bgn_de,
            "end_de": end_de,
            "page_count": page_count,
            "page_no": page_no,
        }
        if corp_code:
            params["corp_code"] = corp_code

        url = f"{DART_BASE}/list.json"
        resp = requests.get(url, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()

        # DART returns status and message when something goes wrong
        status = data.get("status")
        if status and status != "000":
            msg = data.get("message") or data.get("message", "API error")
            raise RuntimeError(f"DART API error: status={status}, message={msg}")

        items = data.get("list") or []
        if not isinstance(items, list):
            # unexpected format
            break

        all_items.extend(items)

        if len(items) < page_count:
            break

        page_no += 1
        time.sleep(sleep)

    df = pd.DataFrame(all_items)
    return df


def filter_major_disclosures(df: pd.DataFrame, keywords: Optional[List[str]] = None) -> pd.DataFrame:
    """Filter DataFrame for rows that likely represent 'major' disclosures.

    The function checks several common text columns and matches any of the provided keywords (case-insensitive).
    Default keywords include Korean terms commonly used for important corporate events.

    Returns filtered DataFrame (copy).
    """
    if df.empty:
        return df.copy()

    if keywords is None:
        keywords = [
            "주요", "중대", "임원", "배당", "합병", "분할", "유상증자", "무상증자",
            "감자", "자기주식", "관리종목", "상장", "상장폐지", "유가증권", "결산",
            "경영권", "인수", "매각", "매출", "영업정지", "영업양수", "호재", "악재",
        ]

    # columns to search in, in order of likely presence in API response
    search_cols = [
        c for c in ["report_nm", "rpt_nm", "report_name", "rpt_name", "title", "rmk"] if c in df.columns
    ]
    if not search_cols:
        # fallback: search all string columns
        search_cols = [c for c, dt in df.dtypes.items() if dt == object]

    pattern = "|".join([kw for kw in keywords])

    mask = pd.Series(False, index=df.index)
    for col in search_cols:
        mask = mask | df[col].astype(str).str.contains(pattern, case=False, na=False)

    return df[mask].copy()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Fetch DART disclosures and filter for 주요 공시")
    parser.add_argument("--bgn", required=True, help="begin date YYYYMMDD")
    parser.add_argument("--end", required=True, help="end date YYYYMMDD")
    parser.add_argument("--corp", required=False, help="corp_code (optional)")
    parser.add_argument("--out", required=False, default=None, help="output path (xlsx or csv). If omitted, prints summary")
    args = parser.parse_args()

    df_all = fetch_disclosure_list(args.bgn, args.end, corp_code=args.corp)
    df_major = filter_major_disclosures(df_all)

    print(f"총 건수: {len(df_all)}, 주요(필터된) 건수: {len(df_major)}")

    if args.out:
        out = args.out
        if out.lower().endswith(".xlsx"):
            df_major.to_excel(out, index=False)
        else:
            df_major.to_csv(out, index=False, encoding="utf-8-sig")
        print(f"저장 완료: {out}")
    else:
        # print top 10
        print(df_major.head(10).to_string(index=False))