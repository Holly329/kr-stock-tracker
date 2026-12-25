"""
한국 주식 52주 신고가 × 이정윤 세무사 조건검색식(A~H) × 외국인·기관 연속매집 자동 수집기

출력 CSV 컬럼:
code,name,sector,isFinance,price,changePct,mcap,opm3y,opmAnnual,opmQ,per,debtRatio,reserveRatio,salesGrowth,foreignDays,instDays,memo

필수 환경변수 (선택사항이지만 유보율·매출증가율·3년평균 영업이익률 자동 수집에 필요):
- OPENDART_API_KEY: 금융감독원 OpenDART 무료 API 키
"""

from __future__ import annotations

import io
import os
import time
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Optional, Tuple

import pandas as pd
import requests
from dotenv import load_dotenv
from pykrx import stock

load_dotenv()

OUTPUT_PATH = Path("data/kr_52w_latest.csv")
DART_API_KEY = os.getenv("OPENDART_API_KEY", "").strip()
MIN_MCAP_EOK = float(os.getenv("MIN_MCAP_EOK", "2000"))
MAX_PER = float(os.getenv("MAX_PER", "20"))
MIN_FLOW_DAYS = int(os.getenv("MIN_FLOW_DAYS", "0"))
NEAR_HIGH_RATIO = float(os.getenv("NEAR_HIGH_RATIO", "0.99"))  # 종가가 52주 고가의 99% 이상이면 신고가권 포함


def get_latest_business_day() -> str:
    """오늘 기준으로 가장 최근 KRX 영업일(YYYYMMDD) 반환."""
    cur = datetime.now()
    for _ in range(10):
        d = cur.strftime("%Y%m%d")
        try:
            df = stock.get_market_ohlcv_by_ticker(d, market="KOSPI")
            if df is not None and not df.empty and df["거래량"].sum() > 0:
                return d
        except Exception:
            pass
        cur -= timedelta(days=1)
    raise RuntimeError("최근 KRX 영업일을 찾지 못했습니다.")


def is_finance_sector(sector: str) -> bool:
    keywords = ("금융", "은행", "증권", "보험", "카드", "캐피탈", "저축", "투자금융", "리츠")
    return any(k in (sector or "") for k in keywords)


def calc_consecutive_buy_days(ticker: str, end_date: str, lookback_days: int = 40) -> Tuple[Optional[int], Optional[int]]:
    """최근 거래일 기준 외국인/기관 순매수(거래대금 또는 수량) 연속 일수 계산."""
    start_date = (datetime.strptime(end_date, "%Y%m%d") - timedelta(days=lookback_days)).strftime("%Y%m%d")
    try:
        df = stock.get_market_trading_value_by_date(start_date, end_date, ticker)
        if df is None or df.empty:
            return None, None
        df = df.sort_index(ascending=False)

        def streak(col: str) -> int:
            if col not in df.columns:
                return 0
            cnt = 0
            for val in df[col]:
                if pd.notna(val) and float(val) > 0:
                    cnt += 1
                else:
                    break
            return cnt

        f_days = streak("외국인합계")
        i_days = streak("기관합계")
        return f_days, i_days
    except Exception:
        return None, None


def is_52w_high(ticker: str, end_date: str) -> Tuple[bool, Optional[float], Optional[float]]:
    """종가/고가 기준 52주 신고가 여부 확인."""
    start_date = (datetime.strptime(end_date, "%Y%m%d") - timedelta(days=365)).strftime("%Y%m%d")
    try:
        ohlcv = stock.get_market_ohlcv_by_date(start_date, end_date, ticker)
        if ohlcv is None or len(ohlcv) < 20:
            return False, None, None
        high_52w = float(ohlcv["고가"].max())
        last_high = float(ohlcv["고가"].iloc[-1])
        last_close = float(ohlcv["종가"].iloc[-1])
        hit = (last_high >= high_52w * NEAR_HIGH_RATIO) or (last_close >= high_52w * NEAR_HIGH_RATIO)
        return hit, last_close, high_52w
    except Exception:
        return False, None, None


def load_dart_corp_map(api_key: str) -> Dict[str, str]:
    """OpenDART 종목코드(6자리) -> 고유번호(corp_code) 매핑 로드."""
    if not api_key:
        return {}
    url = "https://opendart.fss.or.kr/api/corpCode.xml"
    resp = requests.get(url, params={"crtfc_key": api_key}, timeout=30)
    resp.raise_for_status()
    mapping: Dict[str, str] = {}
    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        xml_bytes = zf.read(zf.namelist()[0])
    root = ET.fromstring(xml_bytes)
    for item in root.findall("list"):
        sc = (item.findtext("stock_code") or "").strip()
        cc = (item.findtext("corp_code") or "").strip()
        if sc and cc:
            mapping[sc] = cc
    return mapping


def _to_float(val: Optional[str]) -> Optional[float]:
    if not val:
        return None
    s = str(val).replace(",", "").strip()
    if s in ("", "-", "N/A"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _pick_account(rows: list, account_names: tuple, sj_divs: tuple = ("BS",)) -> Optional[float]:
    """OpenDART fnlttSinglAcntAll 응답에서 재무제표 구분(sj_div) 기준으로 계정 금액 추출."""
    filtered = [r for r in rows if (r.get("sj_div") or "") in sj_divs]
    for key in account_names:
        k_norm = key.replace(" ", "")
        for r in filtered:
            name = (r.get("account_nm") or "").strip().replace(" ", "")
            if name == k_norm:
                amt = _to_float(r.get("thstrm_amount"))
                if amt is not None:
                    return amt
    for key in account_names:
        k_norm = key.replace(" ", "")
        for r in filtered:
            name = (r.get("account_nm") or "").strip().replace(" ", "")
            if k_norm in name and "기타" not in name and "금융" not in name:
                amt = _to_float(r.get("thstrm_amount"))
                if amt is not None:
                    return amt
    return None


def fetch_dart_ratios(api_key: str, corp_code: str, year: int, reprt_code: str = "11011") -> dict:
    """OpenDART 단일회사 전체 재무제표에서 매출액·영업이익·영업이익률·부채비율·유보율·매출증가율 추출."""
    if not api_key or not corp_code:
        return {}
    url = "https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json"
    params = {
        "crtfc_key": api_key,
        "corp_code": corp_code,
        "bsns_year": str(year),
        "reprt_code": reprt_code,
        "fs_div": "CFS",
    }
    try:
        resp = requests.get(url, params=params, timeout=15)
        data = resp.json()
        if data.get("status") != "000":
            params["fs_div"] = "OFS"
            resp = requests.get(url, params=params, timeout=15)
            data = resp.json()
            if data.get("status") != "000":
                return {}
        rows = data.get("list", [])
    except Exception:
        return {}

    def get_pair(keys: tuple) -> Tuple[Optional[float], Optional[float]]:
        is_rows = [r for r in rows if (r.get("sj_div") or "") in ("IS", "CIS")]
        for k in keys:
            k_norm = k.replace(" ", "")
            for r in is_rows:
                nm = (r.get("account_nm") or "").strip().replace(" ", "")
                if nm == k_norm:
                    return _to_float(r.get("thstrm_amount")), _to_float(r.get("frmtrm_amount"))
        for k in keys:
            k_norm = k.replace(" ", "")
            for r in is_rows:
                nm = (r.get("account_nm") or "").strip().replace(" ", "")
                if k_norm in nm and "기타" not in nm and "금융" not in nm:
                    return _to_float(r.get("thstrm_amount")), _to_float(r.get("frmtrm_amount"))
        return None, None

    rev, rev_prev = get_pair(("매출액", "수익(매출액)", "영업수익"))
    op, _ = get_pair(("영업이익", "영업이익(손실)"))
    liab = _pick_account(rows, ("부채총계",), ("BS",))
    equity = _pick_account(rows, ("자본총계",), ("BS",))
    capital = _pick_account(rows, ("자본금",), ("BS",))
    cap_surplus = _pick_account(rows, ("자본잉여금", "주식발행초과금"), ("BS",)) or 0.0
    retained = _pick_account(rows, ("이익잉여금", "결손금"), ("BS",)) or 0.0

    opm = round(op / rev * 100, 2) if (op is not None and rev and rev != 0) else None
    sales_growth = round((rev - rev_prev) / abs(rev_prev) * 100, 2) if (rev is not None and rev_prev and rev_prev != 0) else None
    debt_ratio = round(liab / equity * 100, 2) if (liab is not None and equity and equity > 0) else None
    reserve_ratio = round((cap_surplus + retained) / capital * 100, 2) if (capital and capital > 0) else None

    return {
        "opm": opm,
        "salesGrowth": sales_growth,
        "debtRatio": debt_ratio,
        "reserveRatio": reserve_ratio,
    }

def main() -> None:
    end_date = get_latest_business_day()
    cur_year = int(end_date[:4])
    print(f"[INFO] 기준 영업일: {end_date}")

    # 1) 전 종목 시가총액·등락률·기본지표 조회
    df_cap_kospi = stock.get_market_cap_by_ticker(end_date, market="KOSPI")
    df_cap_kosdaq = stock.get_market_cap_by_ticker(end_date, market="KOSDAQ")
    df_cap = pd.concat([df_cap_kospi, df_cap_kosdaq])

    df_fund_kospi = stock.get_market_fundamental_by_ticker(end_date, market="KOSPI")
    df_fund_kosdaq = stock.get_market_fundamental_by_ticker(end_date, market="KOSDAQ")
    df_fund = pd.concat([df_fund_kospi, df_fund_kosdaq])

    df_ohlcv_kospi = stock.get_market_ohlcv_by_ticker(end_date, market="KOSPI")
    df_ohlcv_kosdaq = stock.get_market_ohlcv_by_ticker(end_date, market="KOSDAQ")
    df_ohlcv = pd.concat([df_ohlcv_kospi, df_ohlcv_kosdaq])

    base = df_cap[["시가총액"]].join(df_fund[["PER", "PBR", "EPS"]], how="inner").join(df_ohlcv[["종가", "등락률"]], how="inner")
    base["mcap_eok"] = base["시가총액"] / 100_000_000

    # 2) 조건 A(시가총액) & E(PER) 1차 빠른 필터 (호출 수 절감)
    cand = base[(base["mcap_eok"] >= MIN_MCAP_EOK) & (base["PER"] > 0) & (base["PER"] <= MAX_PER)]
    print(f"[INFO] 시총 {MIN_MCAP_EOK:.0f}억↑ & PER 0~{MAX_PER:.0f}배 1차 후보: {len(cand)}종목")

    corp_map = load_dart_corp_map(DART_API_KEY)
    if DART_API_KEY:
        print(f"[INFO] OpenDART 고유번호 매핑 완료: {len(corp_map)}종목")
    else:
        print("[WARN] OPENDART_API_KEY 미설정: 유보율·매출증가율·영업이익률 세부항목은 빈칸으로 출력됩니다.")

    rows_out = []
    for ticker, row in cand.iterrows():
        name = stock.get_market_ticker_name(ticker)
        # 우선주 / 스팩 / ETF 단순 제외
        if any(x in name for x in ("스팩", "SPAC", "ETN", "ETF")) or name.endswith("우"):
            continue

        hit, last_close, high_52w = is_52w_high(ticker, end_date)
        if not hit:
            continue

        f_days, i_days = calc_consecutive_buy_days(ticker, end_date)
        if MIN_FLOW_DAYS > 0 and max(f_days or 0, i_days or 0) < MIN_FLOW_DAYS:
            continue

        opm_3y = opm_annual = opm_q = debt_ratio = reserve_ratio = sales_growth = None
        if DART_API_KEY and ticker in corp_map:
            cc = corp_map[ticker]
            annual_list = []
            # 최근 3개 사업연도 사업보고서
            for y in (cur_year - 1, cur_year - 2, cur_year - 3):
                r = fetch_dart_ratios(DART_API_KEY, cc, y, "11011")
                if y == cur_year - 1 and r:
                    opm_annual = r.get("opm")
                    sales_growth = r.get("salesGrowth")
                    debt_ratio = r.get("debtRatio")
                    reserve_ratio = r.get("reserveRatio")
                if r.get("opm") is not None:
                    annual_list.append(r["opm"])
                time.sleep(0.08)
            if annual_list:
                opm_3y = round(sum(annual_list) / len(annual_list), 2)

            # 최근 분기(3분기 우선, 없으면 반기/1분기)
            for code in ("11014", "11012", "11013"):
                rq = fetch_dart_ratios(DART_API_KEY, cc, cur_year, code)
                if rq.get("opm") is not None:
                    opm_q = rq["opm"]
                    break
                time.sleep(0.08)

        sector = ""
        memo_parts = [f"{end_date} 52주 신고가권(고가 {int(high_52w):,}원)" if high_52w else f"{end_date} 52주 신고가권"]
        if f_days and f_days >= 3:
            memo_parts.append(f"외국인 {f_days}일 연속순매수")
        if i_days and i_days >= 3:
            memo_parts.append(f"기관 {i_days}일 연속순매수")

        rows_out.append({
            "code": ticker,
            "name": name,
            "sector": sector,
            "isFinance": "true" if is_finance_sector(sector) else "false",
            "price": round(float(last_close or row["종가"])),
            "changePct": round(float(row["등락률"]), 2),
            "mcap": round(float(row["mcap_eok"])),
            "opm3y": "" if opm_3y is None else opm_3y,
            "opmAnnual": "" if opm_annual is None else opm_annual,
            "opmQ": "" if opm_q is None else opm_q,
            "per": round(float(row["PER"]), 2),
            "debtRatio": "" if debt_ratio is None else debt_ratio,
            "reserveRatio": "" if reserve_ratio is None else reserve_ratio,
            "salesGrowth": "" if sales_growth is None else sales_growth,
            "foreignDays": "" if f_days is None else f_days,
            "instDays": "" if i_days is None else i_days,
            "memo": " · ".join(memo_parts),
        })

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    cols = [
        "code", "name", "sector", "isFinance", "price", "changePct", "mcap",
        "opm3y", "opmAnnual", "opmQ", "per", "debtRatio", "reserveRatio",
        "salesGrowth", "foreignDays", "instDays", "memo",
    ]
    out_df = pd.DataFrame(rows_out, columns=cols)
    out_df.to_csv(OUTPUT_PATH, index=False, encoding="utf-8-sig")
    print(f"[DONE] {OUTPUT_PATH} 저장 완료 ({len(out_df)}종목)")


if __name__ == "__main__":
    main()
