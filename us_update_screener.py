"""
미국 주식 52주 신고가 × 삼박자 프로(PRO) 자동 수집기
- 별도 API 키 불필요 (yfinance 무료 공개 데이터)
- 포함 지표:
  [가격 칸] 52주 신고가권, 50·150·200일선 정배열(미너비니), 200일선 우상향, 52주 저점 대비 상승률, S&P500(SPY) 대비 6개월 상대강도(RS), 거래량 배수
  [가치 칸] 시총($B), 영업이익률(%), FCF($M), OCF($M), FCF Yield(%), ROE(%), PER, PEG, 부채비율(%), 순현금 여부, 매출증가율(%), EPS증가율(%)
  [참고] 기관보유율(%)
- 출력: data/us_52w_latest.csv
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Set

import pandas as pd
import yfinance as yf

OUTPUT_PATH = Path("data/us_52w_latest.csv")
NEAR_HIGH_RATIO = 0.90  # 52주 고가의 90% 이상 (돌파 + 돌파 직전 VCP 후보 포함)
MIN_MCAP_USD = 200_000_000  # 최소 시총 $200M


def get_us_universe() -> List[str]:
    tickers: Set[str] = set()
    headers = {"User-Agent": "Mozilla/5.0"}

    try:
        sp500 = pd.read_html("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", storage_options=headers)[0]
        for s in sp500["Symbol"].dropna().astype(str):
            tickers.add(s.replace(".", "-").strip())
    except Exception as e:
        print(f"[WARN] S&P 500 목록 조회 실패: {e}")

    try:
        tables = pd.read_html("https://en.wikipedia.org/wiki/Nasdaq-100", storage_options=headers)
        for tbl in tables:
            for col in tbl.columns:
                if str(col).strip().lower() in ("ticker", "symbol"):
                    for s in tbl[col].dropna().astype(str):
                        tickers.add(s.replace(".", "-").strip())
                    break
    except Exception as e:
        print(f"[WARN] NASDAQ 100 목록 조회 실패: {e}")

    if not tickers:
        tickers = {
            "AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "AVGO",
            "JPM", "BRK-B", "LLY", "V", "MA", "UNH", "XOM", "COST",
            "CSCO", "ANET", "PANW", "PLTR", "NFLX", "AMD", "ORCL", "CRM"
        }
    return sorted(tickers)


def to_pct(val) -> object:
    if val is None or pd.isna(val):
        return ""
    return round(float(val) * 100, 2)


def to_m_usd(val) -> object:
    if val is None or pd.isna(val):
        return ""
    return round(float(val) / 1_000_000, 1)


def safe_round(val, digits: int = 2) -> object:
    if val is None or pd.isna(val):
        return ""
    return round(float(val), digits)


def main() -> None:
    universe = get_us_universe()
    today_str = datetime.now().strftime("%Y-%m-%d")
    print(f"[INFO] 기준일: {today_str}, 분석 대상 종목 수: {len(universe)}")

    # SPY(S&P 500) 1년 데이터 다운로드 (6개월 상대강도 기준)
    spy_df = yf.download("SPY", period="1y", interval="1d", auto_adjust=False, progress=False)
    spy_ret_6m: Optional[float] = None
    if spy_df is not None and len(spy_df) >= 126:
        s_close = spy_df["Close"].squeeze()
        spy_ret_6m = float((s_close.iloc[-1] / s_close.iloc[-126] - 1) * 100)
        print(f"[INFO] SPY 최근 6개월 수익률: {spy_ret_6m:.2f}%")

    # 전 종목 1년치 일봉 다운로드 (200일선 계산을 위해 1y 사용)
    data = yf.download(
        tickers=universe,
        period="1y",
        interval="1d",
        group_by="ticker",
        auto_adjust=False,
        threads=True,
        progress=False,
    )

    candidates = []
    for sym in universe:
        try:
            df = data[sym] if len(universe) > 1 else data
            if df is None or df.empty:
                continue
            df = df.dropna(subset=["Close", "High", "Low"])
            if len(df) < 130:
                continue

            close = df["Close"].astype(float)
            high_52w = float(df["High"].max())
            low_52w = float(df["Low"].min())
            last_close = float(close.iloc[-1])
            prev_close = float(close.iloc[-2]) if len(close) >= 2 else last_close
            chg_pct = (last_close - prev_close) / prev_close * 100 if prev_close else 0.0

            if last_close < high_52w * NEAR_HIGH_RATIO:
                continue

            # 이동평균선 정배열 (미너비니 트렌드 템플릿)
            ma50 = float(close.rolling(50).mean().iloc[-1])
            ma150 = float(close.rolling(150).mean().iloc[-1]) if len(close) >= 150 else ma50
            ma200_series = close.rolling(200).mean() if len(close) >= 200 else None
            ma200 = float(ma200_series.iloc[-1]) if ma200_series is not None else ma150
            ma200_1m_ago = float(ma200_series.iloc[-22]) if (ma200_series is not None and len(ma200_series) >= 22 and pd.notna(ma200_series.iloc[-22])) else ma200
            ma200_up = ma200 >= ma200_1m_ago
            from_low_pct = round((last_close / low_52w - 1) * 100, 1) if low_52w > 0 else 0.0

            if last_close > ma50 > ma150 > ma200 and ma200_up and from_low_pct >= 30:
                ma_trend = "정배열"
            elif last_close > ma50 and last_close > ma200:
                ma_trend = "혼조"
            else:
                ma_trend = "미달"

            # 6개월 S&P 500 대비 상대강도(RS)
            stock_ret_6m = float((close.iloc[-1] / close.iloc[-126] - 1) * 100)
            rs_spy = round(stock_ret_6m - spy_ret_6m, 2) if spy_ret_6m is not None else ""

            vol_last = float(df["Volume"].iloc[-1]) if "Volume" in df else 0.0
            vol_avg20 = float(df["Volume"].tail(20).mean()) if "Volume" in df else 0.0
            vol_ratio = round(vol_last / vol_avg20, 2) if vol_avg20 > 0 else 1.0

            candidates.append((sym, last_close, chg_pct, high_52w, from_low_pct, ma_trend, rs_spy, vol_ratio))
        except Exception:
            continue

    print(f"[INFO] 52주 신고가권(90%+) 후보: {len(candidates)}종목")

    rows_out = []
    for sym, price, chg, high_52w, from_low_pct, ma_trend, rs_spy, vol_ratio in candidates:
        try:
            info = yf.Ticker(sym).info or {}
            sector = str(info.get("sector") or "").strip()
            is_finance = any(k in sector.lower() for k in ("financial", "bank", "insurance", "reit"))
            mcap = info.get("marketCap")
            if mcap is not None and float(mcap) < MIN_MCAP_USD:
                continue

            pe = info.get("forwardPE") or info.get("trailingPE")
            peg = info.get("pegRatio")
            pbr = info.get("priceToBook")
            roe = info.get("returnOnEquity")
            opm = info.get("operatingMargins")
            debt_ratio = info.get("debtToEquity")
            rev_growth = info.get("revenueGrowth")
            eps_growth = info.get("earningsGrowth")
            ocf = info.get("operatingCashflow")
            fcf = info.get("freeCashflow")
            total_cash = info.get("totalCash")
            total_debt = info.get("totalDebt")
            inst_pct = info.get("heldPercentInstitutions")
            name = str(info.get("shortName") or info.get("longName") or sym).strip()

            fcf_yield = round(float(fcf) / float(mcap) * 100, 2) if (fcf is not None and mcap and float(mcap) > 0) else ""
            if total_cash is not None and total_debt is not None:
                net_cash = "순현금" if float(total_cash) > float(total_debt) else "순부채"
            else:
                net_cash = ""

            memo = f"{today_str} 고가 ${high_52w:,.2f} · 저점대비 +{from_low_pct}% · {ma_trend} · 거래량 {vol_ratio}x"

            rows_out.append({
                "code": sym,
                "name": name,
                "sector": sector,
                "isFinance": "true" if is_finance else "false",
                "price": round(price, 2),
                "changePct": round(chg, 2),
                "mcapB": round(float(mcap) / 1_000_000_000, 2) if mcap is not None else "",
                "maTrend": ma_trend,
                "fromLowPct": from_low_pct,
                "rsSpy": rs_spy,
                "volRatio": vol_ratio,
                "opm": to_pct(opm),
                "per": safe_round(pe, 2),
                "peg": safe_round(peg, 2),
                "pbr": safe_round(pbr, 2),
                "roe": to_pct(roe),
                "fcfYield": fcf_yield,
                "debtRatio": safe_round(debt_ratio, 2),
                "netCash": net_cash,
                "ocfM": to_m_usd(ocf),
                "fcfM": to_m_usd(fcf),
                "salesGrowth": to_pct(rev_growth),
                "epsGrowth": to_pct(eps_growth),
                "instPct": to_pct(inst_pct),
                "memo": memo,
            })
            time.sleep(0.12)
        except Exception:
            continue

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    cols = [
        "code", "name", "sector", "isFinance", "price", "changePct", "mcapB",
        "maTrend", "fromLowPct", "rsSpy", "volRatio", "opm", "per", "peg",
        "pbr", "roe", "fcfYield", "debtRatio", "netCash", "ocfM", "fcfM",
        "salesGrowth", "epsGrowth", "instPct", "memo",
    ]
    pd.DataFrame(rows_out, columns=cols).to_csv(OUTPUT_PATH, index=False, encoding="utf-8-sig")
    print(f"[DONE] {OUTPUT_PATH} 저장 완료 ({len(rows_out)}종목)")


if __name__ == "__main__":
    main()
