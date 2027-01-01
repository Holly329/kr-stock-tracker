"""
체슬리 매수매도 시그널 종목 자동 수집기
- 참고 영상 원칙:
  1) 박세익 전무 (체슬리TV): 주봉 볼린저밴드(20,2) 상단 돌파 + 거래량 증가 = 매수 / RSI(14) 70(또는 50) 하향 돌파 = 매도
  2) 김종봉 대표 (김작가TV): 해당 대표지수(KOSPI/KOSDAQ/S&P500/NASDAQ)보다 강한(아웃퍼폼) 종목 선별
- 포함 지표:
  1W/1M/6M 대표지수 대비 아웃퍼폼(%p), 60일 이격도, 52주 MDD, 52주 최고/최저가, 외국인·기관 연속수급, 이평선 역·정배열 (+ 역→정 전환일)
- 별도 API 키 불필요 (pykrx + yfinance)
- 출력: data/chesley_signals_latest.json
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd

OUTPUT_PATH = Path("data/chesley_signals_latest.json")
MAX_KR_PER_MARKET = 60  # 시총 상위 종목 위주 (실행 시간 단축)
MAX_US_PER_MARKET = 80


def _calc_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, pd.NA)
    return 100 - (100 / (1 + rs))


def _classify_ma(close: pd.Series) -> Tuple[str, Optional[str]]:
    """이평선 배열 상태와 역→정 전환 시 최초 전환 날짜(YYYY-MM-DD)를 반환."""
    if len(close) < 120:
        return "데이터부족", None
    ma5 = close.rolling(5).mean()
    ma20 = close.rolling(20).mean()
    ma60 = close.rolling(60).mean()
    ma120 = close.rolling(120).mean()

    bull_s = (ma5 > ma20) & (ma20 > ma60) & (ma60 > ma120)
    short_bull_s = (ma5 > ma20) & (ma20 > ma60) & (close > ma120)
    state_s = bull_s | short_bull_s
    bear_s = (ma5 < ma20) & (ma20 < ma60) & (ma60 < ma120)

    is_bull = bool(bull_s.iloc[-1])
    is_state = bool(state_s.iloc[-1])
    is_bear = bool(bear_s.iloc[-1])

    if len(close) >= 141:
        was_not_bull = not bool(bull_s.iloc[-21])
    else:
        was_not_bull = False

    if is_state and was_not_bull:
        # 가장 최근 전환(False -> True) 날짜 찾기 (최대 최근 40거래일 탐색)
        turn_date: Optional[str] = None
        max_lookback = min(40, len(state_s) - 1)
        idx = len(state_s) - 1
        while idx > len(state_s) - 1 - max_lookback and idx >= 1:
            if bool(state_s.iloc[idx]) and not bool(state_s.iloc[idx - 1]):
                ts = close.index[idx]
                turn_date = ts.strftime("%Y-%m-%d") if hasattr(ts, "strftime") else str(ts)[:10]
                break
            idx -= 1
        return "역→정 전환", turn_date

    if is_bull:
        return "정배열", None
    if is_bear:
        return "역배열", None
    return "혼조", None


def _analyze_ohlcv(
    df: pd.DataFrame,
    bench_ret: Dict[str, Optional[float]],
    bb_window: int = 20,
    bb_std: float = 2.0,
) -> Optional[Dict[str, object]]:
    """일봉 DataFrame(Close, High, Low, Volume)으로 체슬리 매수/매도 및 보조지표 계산."""
    if df is None or len(df) < 125:
        return None
    df = df.dropna(subset=["Close", "High", "Low"]).copy()
    if len(df) < 125:
        return None

    close = df["Close"].astype(float)
    high = df["High"].astype(float)
    low = df["Low"].astype(float)

    price = float(close.iloc[-1])
    prev = float(close.iloc[-2]) if len(close) >= 2 else price
    chg_pct = round((price / prev - 1) * 100, 2) if prev > 0 else 0.0

    # 60일 이격도
    ma60 = float(close.rolling(60).mean().iloc[-1])
    disparity60 = round((price / ma60) * 100, 2) if ma60 > 0 else None

    # 52주 최고/최저/MDD
    high52w = float(high.tail(252).max())
    low52w = float(low.tail(252).min())
    mdd_pct = round((price - high52w) / high52w * 100, 2) if high52w > 0 else 0.0

    # 1주(5일) / 1개월(21일) / 6개월(126일) 수익률 및 대표지수 대비 아웃퍼폼
    def _ret(n: int) -> Optional[float]:
        if len(close) <= n:
            return None
        ref = float(close.iloc[-(n + 1)])
        return (price / ref - 1) * 100 if ref > 0 else None

    r1w, r1m, r6m = _ret(5), _ret(21), _ret(126)
    rs1w = round(r1w - bench_ret["1w"], 2) if (r1w is not None and bench_ret.get("1w") is not None) else None
    rs1m = round(r1m - bench_ret["1m"], 2) if (r1m is not None and bench_ret.get("1m") is not None) else None
    rs6m = round(r6m - bench_ret["6m"], 2) if (r6m is not None and bench_ret.get("6m") is not None) else None

    # 주봉 리샘플링 → 박세익 전무 주봉 볼린저밴드(20,2) 상단 돌파 + RSI(14) 70/50 하향 돌파
    weekly = df.resample("W-FRI").agg({"Close": "last", "Volume": "sum"}).dropna(subset=["Close"])
    if len(weekly) < bb_window + 2:
        return None

    wc = weekly["Close"].astype(float)
    wv = weekly["Volume"].astype(float)
    w_ma = wc.rolling(bb_window).mean()
    w_std = wc.rolling(bb_window).std()
    w_upper = w_ma + bb_std * w_std

    wc_now, wc_prev = float(wc.iloc[-1]), float(wc.iloc[-2])
    up_now, up_prev = float(w_upper.iloc[-1]), float(w_upper.iloc[-2])
    bb_break = (wc_now > up_now) and (wc_prev <= up_prev)
    bb_above = wc_now > up_now

    w_vol_avg = float(wv.iloc[-6:-1].mean()) if len(wv) >= 6 else float(wv.mean())
    vol_ratio_w = round(float(wv.iloc[-1]) / w_vol_avg, 2) if w_vol_avg > 0 else 1.0
    vol_surge = vol_ratio_w >= 1.2

    w_rsi_series = _calc_rsi(wc, 14)
    rsi_now = float(w_rsi_series.iloc[-1]) if pd.notna(w_rsi_series.iloc[-1]) else None
    rsi_prev = float(w_rsi_series.iloc[-2]) if len(w_rsi_series) >= 2 and pd.notna(w_rsi_series.iloc[-2]) else None

    sell_70 = (rsi_prev is not None and rsi_now is not None and rsi_prev >= 70 and rsi_now < 70)
    sell_50 = (rsi_prev is not None and rsi_now is not None and rsi_prev >= 50 and rsi_now < 50)

    # 대표지수 아웃퍼폼 (1M 또는 6M 양수)
    outperform = ((rs1m is not None and rs1m > 0) or (rs6m is not None and rs6m > 0))
    if bb_break and outperform:
        signal = "매수(돌파)"
    elif bb_above and vol_surge and outperform and (rsi_now is not None and rsi_now < 75):
        signal = "매수(추세)"
    elif sell_70:
        signal = "매도(RSI70↓)"
    elif sell_50 and not outperform:
        signal = "매도(RSI50↓)"
    elif outperform:
        signal = "관심(강세)"
    else:
        signal = "중립"

    ma_status, ma_turn_date = _classify_ma(close)

    return {
        "price": round(price, 2),
        "changePct": chg_pct,
        "disparity60": disparity60,
        "mddPct": mdd_pct,
        "high52w": round(high52w, 2),
        "low52w": round(low52w, 2),
        "rs1w": rs1w,
        "rs1m": rs1m,
        "rs6m": rs6m,
        "bbBreak": bool(bb_break),
        "bbAbove": bool(bb_above),
        "volRatioW": vol_ratio_w,
        "rsi": round(rsi_now, 1) if rsi_now is not None else None,
        "sell70": bool(sell_70),
        "sell50": bool(sell_50),
        "maStatus": ma_status,
        "maTurnDate": ma_turn_date,
        "signal": signal,
    }


def _bench_returns_from_series(close: pd.Series) -> Dict[str, Optional[float]]:
    close = close.dropna().astype(float)
    def _r(n: int) -> Optional[float]:
        if len(close) <= n:
            return None
        ref = float(close.iloc[-(n + 1)])
        return (float(close.iloc[-1]) / ref - 1) * 100 if ref > 0 else None
    return {"1w": _r(5), "1m": _r(21), "6m": _r(126)}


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


def _kr_flow_streak(ticker: str, end_date: str) -> Tuple[Optional[int], Optional[int]]:
    from pykrx import stock

    start = (datetime.strptime(end_date, "%Y%m%d") - timedelta(days=30)).strftime("%Y%m%d")
    try:
        df = stock.get_market_trading_value_by_date(start, end_date, ticker)
        if df is None or df.empty:
            return None, None
        df = df.sort_index(ascending=False)
        def streak(col: str) -> int:
            if col not in df.columns:
                return 0
            c = 0
            for v in df[col]:
                if pd.notna(v) and float(v) > 0:
                    c += 1
                else:
                    break
            return c
        return streak("외국인합계"), streak("기관합계")
    except Exception:
        return None, None


def collect_kr(end_date: str) -> List[Dict[str, object]]:
    from pykrx import stock

    start_date = (datetime.strptime(end_date, "%Y%m%d") - timedelta(days=400)).strftime("%Y%m%d")
    out: List[Dict[str, object]] = []
    for market, idx_code in (("KOSPI", "1001"), ("KOSDAQ", "2001")):
        try:
            idx_df = stock.get_index_ohlcv_by_date(start_date, end_date, idx_code)
            bench_ret = _bench_returns_from_series(idx_df["종가"])
            cap_df = stock.get_market_cap_by_ticker(end_date, market=market).sort_values("시가총액", ascending=False)
            tickers = list(cap_df.index[:MAX_KR_PER_MARKET])
            print(f"[INFO] {market} 시총 상위 {len(tickers)}종목 분석 시작")
            for tk in tickers:
                name = stock.get_market_ticker_name(tk)
                if any(x in name for x in ("스팩", "ETF", "ETN")) or name.endswith("우"):
                    continue
                try:
                    raw = stock.get_market_ohlcv_by_date(start_date, end_date, tk)
                    if raw is None or len(raw) < 125:
                        continue
                    df = raw.rename(columns={"종가": "Close", "고가": "High", "저가": "Low", "거래량": "Volume"})
                    metrics = _analyze_ohlcv(df, bench_ret)
                    if not metrics:
                        continue
                    if metrics["signal"] == "중립" and (metrics["rs1m"] or -999) < 5 and (metrics["rs1w"] or -999) < 3:
                        continue
                    f_days, i_days = _kr_flow_streak(tk, end_date)
                    out.append({
                        "market": market,
                        "code": tk,
                        "name": name,
                        "currency": "KRW",
                        "foreignDays": f_days,
                        "instDays": i_days,
                        **metrics,
                    })
                    time.sleep(0.05)
                except Exception:
                    continue
        except Exception as e:
            print(f"[WARN] {market} 수집 오류: {e}")
    return out


def collect_us() -> List[Dict[str, object]]:
    import yfinance as yf

    headers = {"User-Agent": "Mozilla/5.0"}
    sp500_list: List[str] = []
    nq100_list: List[str] = []
    try:
        tbl = pd.read_html("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", storage_options=headers)[0]
        sp500_list = [s.replace(".", "-").strip() for s in tbl["Symbol"].dropna().astype(str).tolist()][:MAX_US_PER_MARKET]
    except Exception as e:
        print(f"[WARN] S&P500 목록 실패: {e}")
        sp500_list = ["AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "AVGO", "LLY", "JPM", "BRK-B", "V", "UNH", "XOM", "COST", "MA"]

    try:
        tables = pd.read_html("https://en.wikipedia.org/wiki/Nasdaq-100", storage_options=headers)
        for t in tables:
            for col in t.columns:
                if str(col).strip().lower() in ("ticker", "symbol"):
                    nq100_list = [s.replace(".", "-").strip() for s in t[col].dropna().astype(str).tolist()][:MAX_US_PER_MARKET]
                    break
            if nq100_list:
                break
    except Exception as e:
        print(f"[WARN] NASDAQ100 목록 실패: {e}")
        nq100_list = ["AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "AVGO", "TSLA", "COST", "NFLX", "AMD", "PLTR", "PANW", "ANET", "CSCO"]

    spy_df = yf.download("SPY", period="18mo", interval="1d", auto_adjust=False, progress=False)
    qqq_df = yf.download("QQQ", period="18mo", interval="1d", auto_adjust=False, progress=False)
    bench_sp = _bench_returns_from_series(spy_df["Close"].squeeze()) if spy_df is not None and not spy_df.empty else {}
    bench_nq = _bench_returns_from_series(qqq_df["Close"].squeeze()) if qqq_df is not None and not qqq_df.empty else {}

    all_us = sorted(set(sp500_list + nq100_list))
    data = yf.download(all_us, period="18mo", interval="1d", group_by="ticker", auto_adjust=False, threads=True, progress=False)

    out: List[Dict[str, object]] = []
    nq_set = set(nq100_list)
    for sym in all_us:
        try:
            df = data[sym] if len(all_us) > 1 else data
            if df is None or df.empty:
                continue
            market = "NASDAQ" if sym in nq_set else "S&P500"
            bench = bench_nq if market == "NASDAQ" else bench_sp
            metrics = _analyze_ohlcv(df, bench)
            if not metrics:
                continue
            if metrics["signal"] == "중립" and (metrics["rs1m"] or -999) < 5 and (metrics["rs1w"] or -999) < 3:
                continue
            out.append({
                "market": market,
                "code": sym,
                "name": sym,
                "currency": "USD",
                "foreignDays": None,
                "instDays": None,
                **metrics,
            })
        except Exception:
            continue
    return out


def main() -> None:
    end_date = _get_latest_kr_date()
    updated_at = datetime.now().strftime("%Y-%m-%d %H:%M")
    print(f"[INFO] 기준 영업일: {end_date}")

    kr_rows = collect_kr(end_date)
    us_rows = collect_us()
    rows = kr_rows + us_rows

    payload = {
        "updatedAt": updated_at,
        "krBaseDate": end_date,
        "count": len(rows),
        "stocks": rows,
    }
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    buy_cnt = sum(1 for r in rows if str(r.get("signal", "")).startswith("매수"))
    sell_cnt = sum(1 for r in rows if str(r.get("signal", "")).startswith("매도"))
    print(f"[DONE] {OUTPUT_PATH} 저장 완료 (총 {len(rows)}종목 · 매수 {buy_cnt} / 매도 {sell_cnt})")


if __name__ == "__main__":
    main()
