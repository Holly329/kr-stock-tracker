"""
코스피·코스닥 MDD 2종(52주/YTD) + 10년 이평선 + PBR(0.9↓) + 매크로 6종 + 지수·자산 10종 + 3년 평균 자동 수집기
- 매크로 온도계 6종 (추세/레벨 참고, 130% 매도경보 제외):
  VIX, 달러인덱스, 원/달러, 원/엔(100엔), 미국 10년물 금리, WTI 유가
- 지수·자산 10종 (60일 이격도 130% 초과 시 분할매도 시작 경보):
  코스피, 코스닥, SPY, QQQ, SOXX, 일본 닛케이225, 중국 상하이종합, 금(GLD), 은(SLV), 구리(CPER)
- 별도 API 키 불필요 (pykrx + yfinance)
- 출력: data/market_signals_latest.json
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

OUTPUT_PATH = Path("data/market_signals_latest.json")

MACRO_ITEMS = [
    {"id": "m_vix", "name": "VIX (공포지수)", "code": "^VIX", "unit": "", "mult": 1.0, "memo": "20↑ 경계 · 30↑ 공포(폭락장)"},
    {"id": "m_dxy", "name": "달러인덱스 (DXY)", "code": "DX-Y.NYB", "unit": "", "mult": 1.0, "memo": "60일선 대비 달러 강/약"},
    {"id": "m_usdkrw", "name": "원/달러 환율", "code": "KRW=X", "unit": "원", "mult": 1.0, "memo": "외국인 수급·환차익 체크"},
    {"id": "m_jpykrw", "name": "원/엔 환율 (100엔)", "code": "JPYKRW=X", "unit": "원", "mult": 100.0, "memo": "100엔당 원화 환산"},
    {"id": "m_us10y", "name": "미국 10년물 금리", "code": "^TNX", "unit": "%", "mult": 1.0, "memo": "연준 피봇 선행 지표"},
    {"id": "m_wti", "name": "WTI 유가", "code": "CL=F", "unit": "$", "mult": 1.0, "memo": "물가·원자재 압력 체크"},
]

GLOBAL_EQUITY_ITEMS = [
    {"id": "etf_spy", "name": "SPY (S&P 500)", "code": "SPY", "memo": "미국 대형주 대표 · 130%↑ 분할매도"},
    {"id": "etf_qqq", "name": "QQQ (나스닥 100)", "code": "QQQ", "memo": "미국 기술주 대표 · 130%↑ 분할매도"},
    {"id": "etf_soxx", "name": "SOXX (반도체)", "code": "SOXX", "memo": "반도체 섹터 · 130%↑ 분할매도"},
    {"id": "idx_n225", "name": "일본 대표지수 (닛케이225)", "code": "^N225", "memo": "일본 대표 · 130%↑ 분할매도"},
    {"id": "idx_ssec", "name": "중국 대표지수 (상하이종합)", "code": "000001.SS", "memo": "중국 대표 · 130%↑ 분할매도"},
    {"id": "etf_gld", "name": "금 (GLD)", "code": "GLD", "memo": "안전자산 · 130%↑ 과열 점검"},
    {"id": "etf_slv", "name": "은 (SLV)", "code": "SLV", "memo": "귀금속 · 130%↑ 과열 점검"},
    {"id": "etf_cper", "name": "구리 (CPER)", "code": "CPER", "memo": "경기선행 · 130%↑ 과열 점검"},
]

KODEX_ITEMS = [
    {"key": "k200", "name": "KODEX 200", "code": "069500"},
    {"key": "lev", "name": "KODEX 레버리지", "code": "122630"},
]


def _get_latest_kr_date() -> str:
    from pykrx import stock

    cur = datetime.now()
    for _ in range(10):
        d = cur.strftime("%Y%m%d")
        try:
            df = stock.get_index_ohlcv_by_date(d, d, "1001")
            if df is not None and not df.empty:
                return d
        except Exception:
            pass
        cur -= timedelta(days=1)
    return datetime.now().strftime("%Y%m%d")


def _fetch_kr_index_pbr(index_code: str, end_date: str) -> Optional[float]:
    start_date = (datetime.strptime(end_date, "%Y%m%d") - timedelta(days=14)).strftime("%Y%m%d")
    try:
        from pykrx import stock

        df = stock.get_index_fundamental_by_date(start_date, end_date, index_code)
        if df is not None and not df.empty and "PBR" in df.columns:
            val = float(df["PBR"].dropna().iloc[-1])
            if val > 0:
                return round(val, 2)
    except Exception as e:
        print(f"[WARN] pykrx 지수 PBR({index_code}) 조회 실패: {e}")
    return None


def fetch_kr_index_full(index_code: str, yf_symbol: str, end_date: str) -> Dict[str, Optional[float]]:
    start_10y = (datetime.strptime(end_date, "%Y%m%d") - timedelta(days=3900)).strftime("%Y%m%d")
    year_start = f"{end_date[:4]}0101"
    one_year_ago = (datetime.strptime(end_date, "%Y%m%d") - timedelta(days=365)).strftime("%Y%m%d")
    three_year_ago = (datetime.strptime(end_date, "%Y%m%d") - timedelta(days=1095)).strftime("%Y%m%d")
    pbr = _fetch_kr_index_pbr(index_code, end_date)

    try:
        from pykrx import stock

        df = stock.get_index_ohlcv_by_date(start_10y, end_date, index_code)
        if df is not None and len(df) >= 60:
            close = df["종가"].astype(float)
            high = df["고가"].astype(float)
            cur = float(close.iloc[-1])
            ma60 = float(close.rolling(60).mean().iloc[-1])
            df_3y = close[close.index.strftime("%Y%m%d") >= three_year_ago]
            avg3y = float(df_3y.mean()) if len(df_3y) >= 20 else float(close.mean())
            ma10y = float(close.tail(2460).mean()) if len(close) >= 1000 else None
            df_52w = high[high.index.strftime("%Y%m%d") >= one_year_ago]
            peak_52w = float(df_52w.max()) if len(df_52w) > 0 else float(high.max())
            df_ytd = high[high.index.strftime("%Y%m%d") >= year_start]
            peak_ytd = float(df_ytd.max()) if len(df_ytd) > 0 else cur
            return {
                "current": round(cur, 2),
                "ma60": round(ma60, 2),
                "avg3y": round(avg3y, 2),
                "ma10y": round(ma10y, 2) if ma10y is not None else None,
                "pbr": pbr,
                "peak52w": round(peak_52w, 2),
                "peakYtd": round(peak_ytd, 2),
            }
    except Exception as e:
        print(f"[WARN] pykrx 지수({index_code}) 10년 조회 실패: {e}")

    try:
        import yfinance as yf

        df = yf.download(yf_symbol, period="10y", interval="1d", auto_adjust=False, progress=False)
        if df is not None and len(df) >= 60:
            close = df["Close"].squeeze().dropna().astype(float)
            high = df["High"].squeeze().dropna().astype(float)
            cur = float(close.iloc[-1])
            ma60 = float(close.rolling(60).mean().iloc[-1])
            c_3y = close[close.index.strftime("%Y%m%d") >= three_year_ago]
            avg3y = float(c_3y.mean()) if len(c_3y) >= 20 else float(close.mean())
            ma10y = float(close.mean()) if len(close) >= 1000 else None
            h_52w = high[high.index.strftime("%Y%m%d") >= one_year_ago]
            peak_52w = float(h_52w.max()) if len(h_52w) > 0 else float(high.max())
            ytd_mask = high.index.strftime("%Y%m%d") >= year_start
            peak_ytd = float(high[ytd_mask].max()) if ytd_mask.any() else cur
            return {
                "current": round(cur, 2),
                "ma60": round(ma60, 2),
                "avg3y": round(avg3y, 2),
                "ma10y": round(ma10y, 2) if ma10y is not None else None,
                "pbr": pbr,
                "peak52w": round(peak_52w, 2),
                "peakYtd": round(peak_ytd, 2),
            }
    except Exception as e:
        print(f"[WARN] yfinance 지수({yf_symbol}) 10년 조회 실패: {e}")

    return {"current": None, "ma60": None, "avg3y": None, "ma10y": None, "pbr": pbr, "peak52w": None, "peakYtd": None}


def fetch_kr_etf(code: str, end_date: str) -> Dict[str, Optional[float]]:
    start_date = (datetime.strptime(end_date, "%Y%m%d") - timedelta(days=140)).strftime("%Y%m%d")
    try:
        from pykrx import stock

        df = stock.get_market_ohlcv_by_date(start_date, end_date, code)
        if df is not None and len(df) >= 60:
            close = df["종가"].astype(float)
            return {
                "price": round(float(close.iloc[-1]), 2),
                "ma60": round(float(close.rolling(60).mean().iloc[-1]), 2),
            }
    except Exception as e:
        print(f"[WARN] pykrx ETF({code}) 실패: {e}")

    try:
        import yfinance as yf

        df = yf.download(f"{code}.KS", period="6mo", interval="1d", auto_adjust=False, progress=False)
        if df is not None and len(df) >= 60:
            close = df["Close"].squeeze().dropna().astype(float)
            return {
                "price": round(float(close.iloc[-1]), 2),
                "ma60": round(float(close.rolling(60).mean().iloc[-1]), 2),
            }
    except Exception as e:
        print(f"[WARN] yfinance ETF({code}.KS) 실패: {e}")

    return {"price": None, "ma60": None}


def fetch_yf_price_ma60_avg3y(symbol: str, mult: float = 1.0) -> Dict[str, Optional[float]]:
    try:
        import yfinance as yf

        df = yf.download(symbol, period="3y", interval="1d", auto_adjust=False, progress=False)
        if df is not None and len(df) >= 20:
            close = df["Close"].squeeze().dropna().astype(float) * mult
            price = round(float(close.iloc[-1]), 2)
            ma60 = round(float(close.rolling(60).mean().iloc[-1]), 2) if len(close) >= 60 else None
            avg3y = round(float(close.mean()), 2)
            return {"price": price, "ma60": ma60, "avg3y": avg3y}
    except Exception as e:
        print(f"[WARN] yfinance({symbol}) 3y 조회 실패: {e}")
    return {"price": None, "ma60": None, "avg3y": None}


def main() -> None:
    end_date = _get_latest_kr_date()
    updated_at = datetime.now().strftime("%Y-%m-%d %H:%M")
    year_label = end_date[:4]
    print(f"[INFO] 기준 영업일: {end_date} (YTD 연도: {year_label})")

    kospi = fetch_kr_index_full("1001", "^KS11", end_date)
    kosdaq = fetch_kr_index_full("2001", "^KQ11", end_date)

    items: List[Dict[str, object]] = []

    for m in MACRO_ITEMS:
        res = fetch_yf_price_ma60_avg3y(m["code"], m["mult"])
        items.append({
            "id": m["id"],
            "name": m["name"],
            "code": m["code"],
            "group": "macro",
            "unit": m["unit"],
            "price": res["price"],
            "ma60": res["ma60"],
            "avg3y": res["avg3y"],
            "memo": m["memo"],
        })

    items.append({
        "id": "idx_kospi",
        "name": "코스피 (KOSPI)",
        "code": "KOSPI",
        "group": "equity",
        "unit": "",
        "price": kospi["current"],
        "ma60": kospi["ma60"],
        "avg3y": kospi["avg3y"],
        "memo": "MDD·PBR(0.9↓)·10년선 기준",
    })
    items.append({
        "id": "idx_kosdaq",
        "name": "코스닥 (KOSDAQ)",
        "code": "KOSDAQ",
        "group": "equity",
        "unit": "",
        "price": kosdaq["current"],
        "ma60": kosdaq["ma60"],
        "avg3y": kosdaq["avg3y"],
        "memo": "PBR(0.9↓)·10년선·130%↑ 매도",
    })

    for g in GLOBAL_EQUITY_ITEMS:
        res = fetch_yf_price_ma60_avg3y(g["code"], 1.0)
        items.append({
            "id": g["id"],
            "name": g["name"],
            "code": g["code"],
            "group": "equity",
            "unit": "",
            "price": res["price"],
            "ma60": res["ma60"],
            "avg3y": res["avg3y"],
            "memo": g["memo"],
        })

    kodex = {}
    for k in KODEX_ITEMS:
        r = fetch_kr_etf(k["code"], end_date)
        kodex[k["key"]] = {"name": k["name"], "code": k["code"], "price": r["price"], "ma60": r["ma60"]}

    payload = {
        "updatedAt": updated_at,
        "krBaseDate": end_date,
        "ytdYear": year_label,
        "kospi": kospi,
        "kosdaq": kosdaq,
        "kodex": kodex,
        "etfs": items,
    }

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    ok_cnt = sum(1 for x in items if x.get("price") is not None)
    print(f"[DONE] {OUTPUT_PATH} 저장 완료 (KOSPI={kospi.get('current')}, PBR={kospi.get('pbr')}, 10YMA={kospi.get('ma10y')}, 성공={ok_cnt}/{len(items)})")


if __name__ == "__main__":
    main()
