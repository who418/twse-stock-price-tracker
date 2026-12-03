"""TWSE daily close tracker. Start with python -m streamlit run app.py."""

import json
import re
from calendar import monthrange
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from statistics import mean
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import plotly.graph_objects as go
import streamlit as st

TAIPEI = ZoneInfo("Asia/Taipei")
TWSE = "https://www.twse.com.tw"
MONTHLY_REPORT = f"{TWSE}/rwd/zh/afterTrading/STOCK_DAY"
MARKET_REPORT = f"{TWSE}/rwd/zh/afterTrading/FMTQIK"
DIRECTORY = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
CENT = Decimal("0.01")
TICKER = re.compile(r"[0-9]{4,6}[A-Z]{0,2}")
FETCH_ERRORS = (OSError, ValueError, KeyError, IndexError, TypeError, ArithmeticError)


class DataUnavailable(ValueError):
    """The source did not return valid data for the requested period."""


@dataclass(frozen=True)
class Split:
    day: date
    new_units: Decimal
    old_units: Decimal
    source: str
    suspended_from: date | None = None

    @property
    def ratio(self):
        return self.new_units / self.old_units


# Yahoo dates this event at the start of suspension. TWSE gives the resumption date.
OFFICIAL_SPLITS = {
    "0050": (
        Split(
            date(2025, 6, 18), Decimal(4), Decimal(1),
            f"{TWSE}/staticFiles/news/news/tsecnews/8a8216d696b406fc0196ce290acb0065.pdf",
            date(2025, 6, 11),
        ),
    ),
}


def get_json(endpoint, params=None):
    url = endpoint if not params else f"{endpoint}?{urlencode(params)}"
    headers = {"Accept": "application/json", "User-Agent": "Mozilla/5.0"}
    with urlopen(Request(url, headers=headers), timeout=7) as response:
        return json.load(response, parse_float=Decimal)


def report_date(value):
    year, month, day = map(int, value.split("/"))
    return date(year + 1911 if year < 1911 else year, month, day)


def quoted_price(value):
    value = str(value).strip().replace(",", "")
    if value in {"", "--", "---", "None"}:
        return None
    amount = Decimal(value)
    if not amount.is_finite() or amount <= 0:
        raise DataUnavailable("invalid close")
    return amount


@st.cache_data(ttl=900, max_entries=512, show_spinner=False)
def stock_month(code, year, month, requested_day):
    # The modern report and the legacy report both come from TWSE.
    month_start = f"{year}{month:02d}01"
    legacy = f"{TWSE}/exchangeReport/STOCK_DAY"
    alternatives = (
        (MONTHLY_REPORT, month_start),
        (legacy, month_start),
        (legacy, requested_day.strftime("%Y%m%d")),
    )
    for endpoint, query_day in alternatives:
        try:
            report = get_json(endpoint, {"response": "json", "date": query_day, "stockNo": code})
            if report.get("stat") != "OK":
                continue
            name = re.search(
                rf"\b{re.escape(code)}\s+(.+?)\s+各日成交資訊", report["title"]
            ).group(1).strip()
            fields = report["fields"]
            day_column, close_column = fields.index("日期"), fields.index("收盤價")
            rows = {}
            for row in report["data"]:
                day = report_date(row[day_column])
                if (day.year, day.month) != (year, month):
                    raise DataUnavailable("unexpected report month")
                rows[day] = quoted_price(row[close_column])
            if rows:
                return name, rows
        except (*FETCH_ERRORS, AttributeError):
            continue
    raise DataUnavailable(f"{year}-{month:02d}")


@st.cache_data(ttl=900, max_entries=256, show_spinner=False)
def market_month(year, month):
    month_start = f"{year}{month:02d}01"
    sources = (
        (MARKET_REPORT, {"date": month_start, "response": "json"}),
        (f"{TWSE}/exchangeReport/FMTQIK", {"response": "json", "date": month_start}),
    )
    for endpoint, params in sources:
        try:
            report = get_json(endpoint, params)
            if report.get("stat") != "OK":
                continue
            col = report["fields"].index("日期")
            dates = {report_date(row[col]) for row in report["data"]}
            if dates and all((day.year, day.month) == (year, month) for day in dates):
                return dates
        except FETCH_ERRORS:
            continue
    raise DataUnavailable("market calendar unavailable")


@st.cache_data(ttl=3600, max_entries=1, show_spinner=False)
def listed_names():
    return {row["Code"]: row["Name"] for row in get_json(DIRECTORY)}


def yahoo_source(code):
    return f"https://finance.yahoo.com/quote/{code}.TW/history/"


@st.cache_data(ttl=900, max_entries=64, show_spinner=False)
def yahoo_history(code, start, today):
    def timestamp(day):
        return int(datetime.combine(day, time.min, TAIPEI).timestamp())

    params = {
        "events": "splits",
        "interval": "1d",
        "period1": timestamp(start),
        "period2": timestamp(today + timedelta(days=1)),
    }
    # The year-to-date query is useful when the explicit-period request fails.
    variants = [params]
    if start.year == today.year:
        variants.append({"events": "splits", "interval": "1d", "range": "ytd"})

    for variant in variants:
        for host in ("query1", "query2"):
            url = f"https://{host}.finance.yahoo.com/v8/finance/chart/{code}.TW"
            try:
                result = get_json(url, variant)["chart"]["result"][0]
                meta = result["meta"]
                if meta["symbol"] != f"{code}.TW" or meta["currency"] != "TWD":
                    raise DataUnavailable("unexpected security")
                return result
            except FETCH_ERRORS:
                continue
    raise DataUnavailable("Yahoo Finance history unavailable")


def split_events(code, result, start, today):
    known = [split for split in OFFICIAL_SPLITS.get(code, ()) if start <= split.day <= today]
    events = {}
    if result:
        end = today
        market_time = datetime.fromtimestamp(result["meta"]["regularMarketTime"], TAIPEI)
        end = min(end, market_time.date())
        for row in result.get("events", {}).get("splits", {}).values():
            split_day = datetime.fromtimestamp(row["date"], TAIPEI).date()
            if not start <= split_day <= end:
                continue
            new, old = Decimal(row["numerator"]), Decimal(row["denominator"])
            if min(new, old) <= 0:
                raise DataUnavailable("invalid split ratio")
            if any((official.suspended_from or official.day) <= split_day <= official.day
                   and official.ratio == new / old for official in known):
                continue
            events[split_day] = Split(split_day, new, old, yahoo_source(code))
    events.update({split.day: split for split in known})
    return sorted(events.values(), key=lambda split: split.day)


def split_factor(day, splits):
    factor = Decimal(1)
    for split in splits:
        if day < split.day:
            factor *= split.ratio
    return factor


def fallback_closes(result, splits, cutoff, today, confirmed_today):
    # Yahoo's historical close is already split-adjusted. Undo those splits
    # before merging with the exchange's original closes. Ignore Adj Close.
    data = {}
    dates = result["timestamp"]
    quotes = result["indicators"]["quote"][0]["close"]
    market_time = datetime.fromtimestamp(result["meta"]["regularMarketTime"], TAIPEI)
    final_quote_today = (confirmed_today and market_time.date() == today
                         and market_time.time() >= time(13, 30))
    for ts, close in zip(dates, quotes, strict=True):
        day = datetime.fromtimestamp(ts, TAIPEI).date()
        if day > cutoff or (day == today and not final_quote_today) or close is None:
            continue
        close = quoted_price(close)
        if close is not None:
            data[day] = (close * split_factor(day, splits)).quantize(CENT, ROUND_HALF_UP)
    return data


@dataclass
class History:
    name: str | None
    closes: dict
    missing: list
    unknown_months: list
    backup_days: set
    splits: list
    split_check: bool


def load_history(code, year, now):
    today = now.date()
    start = date(year, 1, 1)
    cutoff = min(date(year, 12, 31), today)
    if cutoff == today and now.time() < time(13, 30):
        cutoff -= timedelta(days=1)

    months = range(1, cutoff.month + 1) if cutoff >= start else range(0)
    reports, failures = {}, []
    name = None
    with ThreadPoolExecutor(max_workers=5) as pool:
        jobs = {
            month: pool.submit(
                stock_month, code, year, month, min(cutoff, date(year, month, monthrange(year, month)[1]))
            )
            for month in months
        }
        yahoo_job = pool.submit(yahoo_history, code, start, today)
        for month, job in jobs.items():
            try:
                name, reports[month] = job.result()
            except FETCH_ERRORS:
                failures.append(month)
        try:
            yahoo = yahoo_job.result()
            splits = split_events(code, yahoo, start, today)
        except FETCH_ERRORS:
            yahoo = None
            splits = split_events(code, None, start, today)

        calendar_months = set(failures)
        if cutoff == today and reports.get(today.month, {}).get(today) is None:
            calendar_months.add(today.month)
        calendar_jobs = {month: pool.submit(market_month, year, month) for month in calendar_months}
        calendars = {}
        for month, job in calendar_jobs.items():
            try:
                calendars[month] = {day for day in job.result() if day <= cutoff}
            except FETCH_ERRORS:
                pass

    closes = {day: price for rows in reports.values() for day, price in rows.items()
              if day <= cutoff and price is not None}
    if not name:
        try:
            name = listed_names().get(code)
        except FETCH_ERRORS:
            pass
    if not name and yahoo:
        meta = yahoo["meta"]
        name = meta.get("longName") or meta.get("shortName")

    backup_days = set()
    check_today = cutoff == today and today in calendars.get(today.month, set())
    wanted_months = set(failures)
    if check_today and today not in closes:
        wanted_months.add(today.month)
    if yahoo and wanted_months:
        try:
            backup = fallback_closes(yahoo, splits, cutoff, today, check_today)
            for day, price in backup.items():
                if start <= day <= cutoff and day.month in wanted_months and day not in closes:
                    if day.month not in calendars or day in calendars[day.month]:
                        closes[day] = price
                        backup_days.add(day)
        except FETCH_ERRORS:
            pass

    missing, unknown_months = [], []
    for month in failures:
        if month not in calendars:
            unknown_months.append(month)
            continue
        for day in calendars[month] - closes.keys():
            if not any(split.suspended_from and split.suspended_from <= day < split.day for split in splits):
                missing.append(day)
    if check_today and today not in closes and today not in missing:
        missing.append(today)

    return History(
        name, dict(sorted(closes.items())), sorted(missing), sorted(unknown_months),
        backup_days, [split for split in splits if start <= split.day <= cutoff],
        yahoo is not None,
    )


def format_price(value):
    return f"NT${value.quantize(CENT, ROUND_HALF_UP):,.2f}"


def chart_for(closes, average, splits):
    fig = go.Figure(go.Scatter(
        x=list(closes), y=[float(value) for value in closes.values()],
        mode="lines", name="每日收盤價",
        line={"color": "#237e7c", "width": 2.6},
        hovertemplate="%{x|%Y/%m/%d}<br>收盤價 NT$%{y:,.2f}<extra></extra>",
    ))
    fig.add_hline(y=float(average), line_dash="dash", line_color="#bf6d26", line_width=1.6,
                  annotation_text=f"平均 {format_price(average)}")
    for split in splits:
        fig.add_vline(x=split.day.isoformat(), line_dash="dot", line_color="#9264bb", line_width=1.5)
        fig.add_annotation(x=split.day.isoformat(), y=1, yref="paper", showarrow=False,
                           text=f"分割 {split.new_units:g}:{split.old_units:g}", yshift=10)
    fig.update_layout(
        height=410, margin={"l": 12, "r": 18, "t": 32, "b": 10},
        xaxis_title="交易日期", yaxis_title="收盤價（新台幣）",
        hovermode="x", showlegend=False,
    )
    return fig


def render(history, code, year, now):
    if history.name:
        st.subheader(f"{code}　{history.name}")
    if not history.closes:
        st.error("查無可用的收盤資料。請確認證券代號、選擇的年份及網路連線。")

    if history.missing or history.unknown_months:
        st.warning("資料不完整。若顯示平均價，該數值僅依已取得的收盤價計算。", icon="⚠️")
        if history.missing:
            with st.expander(f"未取得收盤價的市場交易日（{len(history.missing)} 天）"):
                st.write("、".join(day.strftime("%m/%d") for day in history.missing))
                st.caption("這些日期可能包含個別證券尚未上市或暫停交易的日子。")
        if history.unknown_months:
            months = "、".join(f"{year}/{month:02d}" for month in history.unknown_months)
            st.caption(f"無法確認交易日的月份：{months}")

    if history.closes:
        first, last = next(iter(history.closes)), next(reversed(history.closes))
        average = mean(history.closes.values())
        period = "年初至今" if year == now.year else "全年"
        st.caption(f"{year} {period}　|　實際資料 {first:%Y/%m/%d} 至 {last:%Y/%m/%d}（台灣時間）")
        average_label = "部分資料平均收盤價" if history.missing or history.unknown_months else "平均收盤價"
        for column, (label, value) in zip(st.columns(3), (
            (average_label, format_price(average)),
            ("最新收盤價", format_price(history.closes[last])),
            ("計入交易日", f"{len(history.closes):,} 天"),
        )):
            column.metric(label, value)
        st.plotly_chart(chart_for(history.closes, average, history.splits),
                        use_container_width=True, config={"displaylogo": False})

        if history.splits:
            split_summary = "、".join(
                f"[{split.day:%Y/%m/%d}（{split.new_units:g}:{split.old_units:g}）]({split.source})"
                for split in history.splits
            )
            adjusted = mean(price / split_factor(day, history.splits) for day, price in history.closes.items())
            st.info(f"分割／反分割：{split_summary}。依期末單位換算的{average_label}為 **{format_price(adjusted)}**。圖表採原始收盤價。")
        if not history.split_check:
            st.caption("目前無法完整核對分割紀錄。")

    source = f"{TWSE}/zh/trading/historical/stock-day.html"
    st.caption(f"資料來源：[臺灣證券交易所個股日成交資訊]({source})")
    if history.backup_days:
        with st.expander(f"查看備援資料（{len(history.backup_days)} 個交易日）"):
            st.markdown(f"[Yahoo Finance]({yahoo_source(code)}) 補足以下日期。若期間有分割，收盤價依分割比率還原。")
            st.write("、".join(day.strftime("%m/%d") for day in sorted(history.backup_days)))


def main():
    st.set_page_config(page_title="TWSE Stock Price Tracker", page_icon="📈", layout="wide")
    st.title("TWSE Stock Price Tracker")
    st.caption("台股與 ETF 的年度平均收盤價")
    now = datetime.now(TAIPEI)
    with st.form("lookup", border=False):
        ticker_col, year_col, submit_col = st.columns([2, 1, 1], vertical_alignment="bottom")
        ticker = ticker_col.text_input("證券代號", value="0050", max_chars=10, placeholder="例如 2618")
        year = year_col.selectbox("年份", range(now.year, 2009, -1))
        submitted = submit_col.form_submit_button("查詢", type="primary", use_container_width=True)

    if submitted or "last_lookup" not in st.session_state:
        code = ticker.strip().upper()
        if not TICKER.fullmatch(code):
            st.error("請輸入證券代號，例如 2618 或 0050。")
            return
        with st.spinner("正在取得每日收盤價…"):
            st.session_state.last_lookup = (code, year, now, load_history(code, year, now))

    code, year, lookup_time, history = st.session_state.last_lookup
    render(history, code, year, lookup_time)


if __name__ == "__main__":
    main()
