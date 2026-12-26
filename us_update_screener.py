"""
미국 주식 52주 신고가 × 삼박자 프로(PRO) 자동 수집기 (재무 데이터 보강 버전)
- 별도 API 키 불필요 (yfinance 무료 공개 데이터)
- GitHub Actions에서 .info 호출이 막히거나 비어 올 때를 대비해
  1) 정배열·RS 상위 종목 우선 조회
  2) 재시도(backoff) + fast_info / 재무제표(income_stmt, balance_sheet, cashflow) 자동 폴백
  3) 수집 성공/실패 건수 로그 출력
- 출력: data/us_52w_latest.csv
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import pandas as pd
import yfinance as yf

OUTPUT_PATH = Path("data/us_52w_latest.csv")
NEAR_HIGH_RATIO = 0.90  # 52주 고가의 90% 이상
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


def to_pct(val: Any) -> object:
    if val is None or pd.isna(val):
        return ""
    return round(float(val) * 100, 2)


def to_m_usd(val: Any) -> object:
    if val is None or pd.isna(val):
        return ""
    return round(float(val) / 1_000_000, 1)


def safe_round(val: Any, digits: int = 2) -> object:
    if val is None or pd.isna(val):
        return ""
    return round(float(val), digits)


def _pick_stmt_val(df: Optional[pd.DataFrame], keys: Tuple[str, ...], col_idx: int = 0) -> Optional[float]:
    if df is None or df.empty or df.shape[1] <= col_idx:
        return None
    idx_map = {str(k).strip().lower(): k for k in df.index}
    for key in keys:
        kl = key.lower()
        if kl in idx_map:
            val = df.loc[idx_map[kl]].iloc[col_idx]
            if pd.notna(val):
                try:
                    return float(val)
                except Exception:
                    pass
    return None


def fetch_fundamentals(sym: str) -> Dict[str, Any]:
    """Yahoo Finance .info 조회 후 비어 있으면 fast_info 및 재무제표로 폴백."""
    t = yf.Ticker(sym)
    info: Dict[str, Any] = {}

    for attempt in range(2):
        try:
            raw = t.info
            if isinstance(raw, dict) and (raw.get("marketCap") or raw.get("shortName") or raw.get("operatingMargins")):
                info = raw
                break
        except Exception as e:
            if attempt == 0:
                time.sleep(0.8)
            else:
                print(f"[WARN] {sym} .info 조회 실패: {e}")
        time.sleep(0.35)

    mcap = info.get("marketCap")
    if mcap is None:
        try:
            fi = t.fast_info
            if fi is not None:
                mcap = fi.get("market_cap") or getattr(fi, "market_cap", None)
        except Exception:
            pass

    sector = str(info.get("sector") or "").strip()
    name = str(info.get("shortName") or info.get("longName") or sym).strip()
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

    # .info가 비어 핵심 지표가 없을 때 재무제표(income_stmt / balance_sheet / cashflow) 폴백
    need_stmt = any(x is None for x in (opm, rev_growth, fcf, total_cash, total_debt))
    if need_stmt:
        try:
            inc = t.income_stmt
            rev_now = _pick_stmt_val(inc, ("Total Revenue", "Operating Revenue"), 0)
            rev_prev = _pick_stmt_val(inc, ("Total Revenue", "Operating Revenue"), 1)
            op_now = _pick_stmt_val(inc, ("Operating Income", "EBIT"), 0)
            ni_now = _pick_stmt_val(inc, ("Net Income", "Net Income Common Stockholders"), 0)
            if opm is None and op_now is not None and rev_now and rev_now > 0:
                opm = op_now / rev_now
            if rev_growth is None and rev_now is not None and rev_prev and rev_prev > 0:
                rev_growth = (rev_now - rev_prev) / abs(rev_prev)
        except Exception:
            ni_now = None

        try:
            bs = t.balance_sheet
            eq_now = _pick_stmt_val(bs, ("Stockholders Equity", "Total Equity Gross Minority Interest"), 0)
            debt_now = _pick_stmt_val(bs, ("Total Debt", "Long Term Debt And Capital Lease Obligation"), 0)
            cash_now = _pick_stmt_val(bs, ("Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments"), 0)
            if total_debt is None and debt_now is not None:
                total_debt = debt_now
            if total_cash is None and cash_now is not None:
                total_cash = cash_now
            if debt_ratio is None and debt_now is not None and eq_now and eq_now > 0:
                debt_ratio = (debt_now / eq_now) * 100
            if roe is None and ni_now is not None and eq_now and eq_now > 0:
                roe = ni_now / eq_now
        except Exception:
            pass

        try:
            cf = t.cashflow
            ocf_now = _pick_stmt_val(cf, ("Operating Cash Flow", "Cash Flow From Continuing Operating Activities"), 0)
            fcf_now = _pick_stmt_val(cf, ("Free Cash Flow",), 0)
            if ocf is None and ocf_now is not None:
                ocf = ocf_now
            if fcf is None and fcf_now is not None:
                fcf = fcf_now
        except Exception:
            pass

    return {
        "name": name,
        "sector": sector,
        "mcap": mcap,
        "pe": pe,
        "peg": peg,
        "pbr": pbr,
        "roe": roe,
        "opm": opm,
        "debt_ratio": debt_ratio,
        "rev_growth": rev_growth,
        "eps_growth": eps_growth,
        "ocf": ocf,
        "fcf": fcf,
        "total_cash": total_cash,
        "total_debt": total_debt,
        "inst_pct": inst_pct,
    }


def main() -> None:
    universe = get_us_universe()
    today_str = datetime.now().strftime("%Y-%m-%d")
    print(f"[INFO] 기준일: {today_str}, 분석 대상 종목 수: {len(universe)}")

    spy_df = yf.download("SPY", period="1y", interval="1d", auto_adjust=False, progress=False)
    spy_ret_6m: Optional[float] = None
    if spy_df is not None and len(spy_df) >= 126:
        s_close = spy_df["Close"].squeeze()
        spy_ret_6m = float((s_close.iloc[-1] / s_close.iloc[-126] - 1) * 100)
        print(f"[INFO] SPY 최근 6개월 수익률: {spy_ret_6m:.2f}%")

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

            ma50 = float(close.rolling(50).mean().iloc[-1])
            ma150 = float(close.rolling(150).mean().iloc[-1]) if len(close) >= 150 else ma50
            ma200_series = close.rolling(200).mean() if len(close) >= 200 else None
            ma200 = float(ma200_series.iloc[-1]) if ma200_series is not None else ma150
            ma200_1m_ago = (
                float(ma200_series.iloc[-22])
                if (ma200_series is not None and len(ma200_series) >= 22 and pd.notna(ma200_series.iloc[-22]))
                else ma200
            )
            ma200_up = ma200 >= ma200_1m_ago
            from_low_pct = round((last_close / low_52w - 1) * 100, 1) if low_52w > 0 else 0.0

            if last_close > ma50 > ma150 > ma200 and ma200_up and from_low_pct >= 30:
                ma_trend = "정배열"
            elif last_close > ma50 and last_close > ma200:
                ma_trend = "혼조"
            else:
                ma_trend = "미달"

            stock_ret_6m = float((close.iloc[-1] / close.iloc[-126] - 1) * 100)
            rs_spy = round(stock_ret_6m - spy_ret_6m, 2) if spy_ret_6m is not None else ""

            vol_last = float(df["Volume"].iloc[-1]) if "Volume" in df else 0.0
            vol_avg20 = float(df["Volume"].tail(20).mean()) if "Volume" in df else 0.0
            vol_ratio = round(vol_last / vol_avg20, 2) if vol_avg20 > 0 else 1.0

            candidates.append((sym, last_close, chg_pct, high_52w, from_low_pct, ma_trend, rs_spy, vol_ratio))
        except Exception:
            continue

    # 정배열 우선 + SPY 대비 RS 높은 순으로 정렬 (핵심 주도주부터 재무정보 조회)
    trend_rank = {"정배열": 0, "혼조": 1, "미달": 2}
    candidates.sort(key=lambda x: (trend_rank.get(x[5], 9), -(x[6] if isinstance(x[6], (int, float)) else -999)))
    print(f"[INFO] 52주 신고가권(90%+) 후보: {len(candidates)}종목")

    rows_out = []
    filled_count = 0
    for idx, (sym, price, chg, high_52w, from_low_pct, ma_trend, rs_spy, vol_ratio) in enumerate(candidates, 1):
        try:
            f = fetch_fundamentals(sym)
            sector = f["sector"]
            is_finance = any(k in sector.lower() for k in ("financial", "bank", "insurance", "reit"))
            mcap = f["mcap"]
            if mcap is not None and float(mcap) < MIN_MCAP_USD:
                continue

            fcf = f["fcf"]
            total_cash = f["total_cash"]
            total_debt = f["total_debt"]

            if any(f[k] is not None for k in ("opm", "fcf", "mcap", "pe")):
                filled_count += 1

            fcf_yield = (
                round(float(fcf) / float(mcap) * 100, 2)
                if (fcf is not None and mcap and float(mcap) > 0)
                else ""
            )
            if total_cash is not None and total_debt is not None:
                net_cash = "순현금" if float(total_cash) > float(total_debt) else "순부채"
            else:
                net_cash = ""

            memo = f"{today_str} 고가 ${high_52w:,.2f} · 저점대비 +{from_low_pct}% · {ma_trend} · 거래량 {vol_ratio}x"

            rows_out.append({
                "code": sym,
                "name": f["name"],
                "sector": sector,
                "isFinance": "true" if is_finance else "false",
                "price": round(price, 2),
                "changePct": round(chg, 2),
                "mcapB": round(float(mcap) / 1_000_000_000, 2) if mcap is not None else "",
                "maTrend": ma_trend,
                "fromLowPct": from_low_pct,
                "rsSpy": rs_spy,
                "volRatio": vol_ratio,
                "opm": to_pct(f["opm"]),
                "per": safe_round(f["pe"], 2),
                "peg": safe_round(f["peg"], 2),
                "pbr": safe_round(f["pbr"], 2),
                "roe": to_pct(f["roe"]),
                "fcfYield": fcf_yield,
                "debtRatio": safe_round(f["debt_ratio"], 2),
                "netCash": net_cash,
                "ocfM": to_m_usd(f["ocf"]),
                "fcfM": to_m_usd(fcf),
                "salesGrowth": to_pct(f["rev_growth"]),
                "epsGrowth": to_pct(f["eps_growth"]),
                "instPct": to_pct(f["inst_pct"]),
                "memo": memo,
            })

            if idx % 20 == 0:
                print(f"[INFO] 진행률 {idx}/{len(candidates)} (재무 채움: {filled_count})")
            time.sleep(0.25)
        except Exception as e:
            print(f"[WARN] {sym} 처리 중 오류: {e}")
            continue

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    cols = [
        "code", "name", "sector", "isFinance", "price", "changePct", "mcapB",
        "maTrend", "fromLowPct", "rsSpy", "volRatio", "opm", "per", "peg",
        "pbr", "roe", "fcfYield", "debtRatio", "netCash", "ocfM", "fcfM",
        "salesGrowth", "epsGrowth", "instPct", "memo",
    ]
    pd.DataFrame(rows_out, columns=cols).to_csv(OUTPUT_PATH, index=False, encoding="utf-8-sig")
    print(f"[DONE] {OUTPUT_PATH} 저장 완료 ({len(rows_out)}종목, 재무 채움 성공: {filled_count}종목)")


if __name__ == "__main__":
    main()
