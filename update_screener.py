"""
한국 주식 52주 신고가 × 이정윤 세무사 조건검색식(A~H) × 외국인·기관 연속매집 자동 수집기
(PBR, ROE, 영업활동 현금흐름 OCF, 잉여현금흐름 FCF, KOSPI/KOSDAQ 6M 상대강도 RS, 이평선 역→정 전환 판별 포함 버전)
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
NEAR_HIGH_RATIO = float(os.getenv("NEAR_HIGH_RATIO", "0.99"))


def get_latest_business_day() -> str:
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

        return streak("외국인합계"), streak("기관합계")
    except Exception:
        return None, None


def calc_index_6m_return(index_code: str, end_date: str) -> Optional[float]:
    """KOSPI(1001) / KOSDAQ(2001) 최근 약 6개월(126거래일) 수익률(%) 계산."""
    start_date = (datetime.strptime(end_date, "%Y%m%d") - timedelta(days=200)).strftime("%Y%m%d")
    try:
        df = stock.get_index_ohlcv_by_date(start_date, end_date, index_code)
        if df is None or len(df) < 20 or "종가" not in df.columns:
            return None
        last_close = float(df["종가"].iloc[-1])
        ref_close = float(df["종가"].iloc[-126]) if len(df) >= 126 else float(df["종가"].iloc[0])
        if ref_close <= 0:
            return None
        return round((last_close / ref_close - 1) * 100, 2)
    except Exception as e:
        print(f"[WARN] 지수({index_code}) 6개월 수익률 조회 실패: {e}")
        return None


def _classify_ma_alignment(close_series: pd.Series) -> str:
    """5·20·60·120일 이동평균선으로 정배열 / 역→정 전환 / 혼조 / 역배열 판별."""
    if close_series is None or len(close_series) < 120:
        return ""
    ma5 = close_series.rolling(5).mean()
    ma20 = close_series.rolling(20).mean()
    ma60 = close_series.rolling(60).mean()
    ma120 = close_series.rolling(120).mean()

    c_now = float(close_series.iloc[-1])
    m5, m20, m60, m120 = float(ma5.iloc[-1]), float(ma20.iloc[-1]), float(ma60.iloc[-1]), float(ma120.iloc[-1])

    is_full_bull = (m5 > m20 > m60 > m120)
    is_short_bull = (m5 > m20 > m60) and (c_now > m120)
    is_full_bear = (m5 < m20 < m60 < m120)

    if len(close_series) >= 141:
        pm5 = float(ma5.iloc[-21])
        pm20 = float(ma20.iloc[-21])
        pm60 = float(ma60.iloc[-21])
        pm120 = float(ma120.iloc[-21])
        was_full_bull = (pm5 > pm20 > pm60 > pm120)
        was_not_bull = (pm20 <= pm60) or (pm60 <= pm120) or (not was_full_bull)
    else:
        was_not_bull = False

    if (is_full_bull or is_short_bull) and was_not_bull:
        return "역→정 전환"
    if is_full_bull:
        return "정배열"
    if is_full_bear:
        return "역배열"
    return "혼조"


def is_52w_high(ticker: str, end_date: str) -> Tuple[bool, Optional[float], Optional[float], Optional[float], str]:
    start_date = (datetime.strptime(end_date, "%Y%m%d") - timedelta(days=365)).strftime("%Y%m%d")
    try:
        ohlcv = stock.get_market_ohlcv_by_date(start_date, end_date, ticker)
        if ohlcv is None or len(ohlcv) < 20:
            return False, None, None, None, ""
        high_52w = float(ohlcv["고가"].max())
        last_high = float(ohlcv["고가"].iloc[-1])
        last_close = float(ohlcv["종가"].iloc[-1])
        hit = (last_high >= high_52w * NEAR_HIGH_RATIO) or (last_close >= high_52w * NEAR_HIGH_RATIO)
        ret_6m = None
        if len(ohlcv) >= 120:
            ref_close = float(ohlcv["종가"].iloc[-126]) if len(ohlcv) >= 126 else float(ohlcv["종가"].iloc[0])
            if ref_close > 0:
                ret_6m = round((last_close / ref_close - 1) * 100, 2)
        ma_status = _classify_ma_alignment(ohlcv["종가"]) if hit else ""
        return hit, last_close, high_52w, ret_6m, ma_status
    except Exception:
        return False, None, None, None, ""


def load_dart_corp_map(api_key: str) -> Dict[str, str]:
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

    ocf_raw = _pick_account(rows, ("영업활동현금흐름", "영업활동으로인한현금흐름", "영업활동순현금흐름"), ("CF",))
    capex_tangible = _pick_account(rows, ("유형자산의취득", "유형자산의증가"), ("CF",)) or 0.0
    capex_intangible = _pick_account(rows, ("무형자산의취득", "무형자산의증가"), ("CF",)) or 0.0
    ocf = round(ocf_raw / 100_000_000, 1) if ocf_raw is not None else None
    fcf = round((ocf_raw - abs(capex_tangible) - abs(capex_intangible)) / 100_000_000, 1) if ocf_raw is not None else None

    return {
        "opm": opm,
        "salesGrowth": sales_growth,
        "debtRatio": debt_ratio,
        "reserveRatio": reserve_ratio,
        "ocf": ocf,
        "fcf": fcf,
    }


def main() -> None:
    end_date = get_latest_business_day()
    cur_year = int(end_date[:4])
    print(f"[INFO] 기준 영업일: {end_date}")

    kospi_cap = stock.get_market_cap_by_ticker(end_date, market="KOSPI")
    kosdaq_cap = stock.get_market_cap_by_ticker(end_date, market="KOSDAQ")
    market_map: Dict[str, str] = {}
    for tk in kospi_cap.index:
        market_map[tk] = "KOSPI"
    for tk in kosdaq_cap.index:
        market_map[tk] = "KOSDAQ"

    idx_ret_6m = {
        "KOSPI": calc_index_6m_return("1001", end_date),
        "KOSDAQ": calc_index_6m_return("2001", end_date),
    }
    print(f"[INFO] 6개월 지수 수익률 — KOSPI: {idx_ret_6m['KOSPI']}% / KOSDAQ: {idx_ret_6m['KOSDAQ']}%")

    df_cap = pd.concat([kospi_cap, kosdaq_cap])
    df_fund = pd.concat([
        stock.get_market_fundamental_by_ticker(end_date, market="KOSPI"),
        stock.get_market_fundamental_by_ticker(end_date, market="KOSDAQ"),
    ])
    df_ohlcv = pd.concat([
        stock.get_market_ohlcv_by_ticker(end_date, market="KOSPI"),
        stock.get_market_ohlcv_by_ticker(end_date, market="KOSDAQ"),
    ])

    base = (
        df_cap[["시가총액"]]
        .join(df_fund[["PER", "PBR", "EPS"]], how="inner")
        .join(df_ohlcv[["종가", "등락률"]], how="inner")
    )
    base["mcap_eok"] = base["시가총액"] / 100_000_000

    cand = base[(base["mcap_eok"] >= MIN_MCAP_EOK) & (base["PER"] > 0) & (base["PER"] <= MAX_PER)]
    print(f"[INFO] 시총 {MIN_MCAP_EOK:.0f}억↑ & PER 0~{MAX_PER:.0f}배 1차 후보: {len(cand)}종목")

    corp_map = load_dart_corp_map(DART_API_KEY)
    if DART_API_KEY:
        print(f"[INFO] OpenDART 고유번호 매핑 완료: {len(corp_map)}종목")
    else:
        print("[WARN] OPENDART_API_KEY 미설정")

    rows_out = []
    for ticker, row in cand.iterrows():
        name = stock.get_market_ticker_name(ticker)
        if any(x in name for x in ("스팩", "SPAC", "ETN", "ETF")) or name.endswith("우"):
            continue

        hit, last_close, high_52w, ret_6m, ma_status = is_52w_high(ticker, end_date)
        if not hit:
            continue

        market = market_map.get(ticker, "")
        bench_ret = idx_ret_6m.get(market)
        rs_index = round(ret_6m - bench_ret, 2) if (ret_6m is not None and bench_ret is not None) else None

        f_days, i_days = calc_consecutive_buy_days(ticker, end_date)
        if MIN_FLOW_DAYS > 0 and max(f_days or 0, i_days or 0) < MIN_FLOW_DAYS:
            continue

        opm_3y = opm_annual = opm_q = debt_ratio = reserve_ratio = sales_growth = ocf = fcf = None
        if DART_API_KEY and ticker in corp_map:
            cc = corp_map[ticker]
            annual_list = []
            for y in (cur_year - 1, cur_year - 2, cur_year - 3):
                r = fetch_dart_ratios(DART_API_KEY, cc, y, "11011")
                if y == cur_year - 1 and r:
                    opm_annual = r.get("opm")
                    sales_growth = r.get("salesGrowth")
                    debt_ratio = r.get("debtRatio")
                    reserve_ratio = r.get("reserveRatio")
                    ocf = r.get("ocf")
                    fcf = r.get("fcf")
                if r.get("opm") is not None:
                    annual_list.append(r["opm"])
                time.sleep(0.08)
            if annual_list:
                opm_3y = round(sum(annual_list) / len(annual_list), 2)

            for code in ("11014", "11012", "11013"):
                rq = fetch_dart_ratios(DART_API_KEY, cc, cur_year, code)
                if rq.get("opm") is not None:
                    opm_q = rq["opm"]
                    break
                time.sleep(0.08)

        sector = ""
        memo_parts = [f"{end_date} 52주 신고가권(고가 {int(high_52w):,}원)" if high_52w else f"{end_date} 52주 신고가권"]
        if ma_status:
            memo_parts.append(f"이평선 {ma_status}")
        if rs_index is not None:
            sign = "+" if rs_index >= 0 else ""
            memo_parts.append(f"6M RS vs {market} {sign}{rs_index}%p")
        if f_days and f_days >= 3:
            memo_parts.append(f"외국인 {f_days}일 연속순매수")
        if i_days and i_days >= 3:
            memo_parts.append(f"기관 {i_days}일 연속순매수")

        per_val = float(row["PER"])
        pbr_val = float(row["PBR"]) if pd.notna(row["PBR"]) else None
        roe_val = round(pbr_val / per_val * 100, 2) if (pbr_val is not None and per_val > 0) else None

        rows_out.append({
            "code": ticker,
            "name": name,
            "market": market,
            "sector": sector,
            "isFinance": "true" if is_finance_sector(sector) else "false",
            "price": round(float(last_close or row["종가"])),
            "changePct": round(float(row["등락률"]), 2),
            "mcap": round(float(row["mcap_eok"])),
            "opm3y": "" if opm_3y is None else opm_3y,
            "opmAnnual": "" if opm_annual is None else opm_annual,
            "opmQ": "" if opm_q is None else opm_q,
            "per": round(per_val, 2),
            "pbr": "" if pbr_val is None else round(pbr_val, 2),
            "roe": "" if roe_val is None else roe_val,
            "debtRatio": "" if debt_ratio is None else debt_ratio,
            "reserveRatio": "" if reserve_ratio is None else reserve_ratio,
            "ocf": "" if ocf is None else ocf,
            "fcf": "" if fcf is None else fcf,
            "salesGrowth": "" if sales_growth is None else sales_growth,
            "rsIndex": "" if rs_index is None else rs_index,
            "maStatus": ma_status,
            "foreignDays": "" if f_days is None else f_days,
            "instDays": "" if i_days is None else i_days,
            "memo": " · ".join(memo_parts),
        })

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    cols = [
        "code", "name", "market", "sector", "isFinance", "price", "changePct", "mcap",
        "opm3y", "opmAnnual", "opmQ", "per", "pbr", "roe", "debtRatio",
        "reserveRatio", "ocf", "fcf", "salesGrowth", "rsIndex", "maStatus", "foreignDays", "instDays", "memo",
    ]
    out_df = pd.DataFrame(rows_out, columns=cols)
    out_df.to_csv(OUTPUT_PATH, index=False, encoding="utf-8-sig")
    print(f"[DONE] {OUTPUT_PATH} 저장 완료 ({len(out_df)}종목)")


if __name__ == "__main__":
    main()
