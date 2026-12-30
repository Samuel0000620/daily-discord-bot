#!/usr/bin/env python3
"""
每日 09:00 晨間綜合簡報 Discord Webhook 推播程式

功能：
1. 新北市板橋區、台北市當日天氣預報與穿搭建議（Open-Meteo，免 API Key）
2. 昨日美股四大指數（道瓊 / 標普 500 / 那斯達克 / 費半）、台股加權指數與台積電（Yahoo Finance），以及美台股重點新聞（Google News RSS，附可點擊連結）
3. 過去 48 小時 AI 模型最新消息（GPT、Claude、Gemini、Qwen、DeepSeek）；搜不到時明確報備「未搜尋到相關資料」
4. 自動依 Discord 字數上限分段發送至指定 Webhook

使用方式：
  export DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..."
  python daily_discord_bot.py
"""

from __future__ import annotations

import html
import os
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote_plus

import requests

TZ_TAIPEI = timezone(timedelta(hours=8))
USER_AGENT = (
    "Mozilla/5.0 (compatible; DailyBriefingBot/1.0; +https://github.com/)"
)
TIMEOUT = 15

LOCATIONS = [
    ("新北市板橋區", 25.0119, 121.4638),
    ("台北市", 25.0330, 121.5654),
]

WMO_WEATHER_MAP = {
    0: "晴朗",
    1: "大致晴朗",
    2: "局部多雲",
    3: "陰天",
    45: "有霧",
    48: "霧霾結霜",
    51: "毛毛雨（微弱）",
    53: "毛毛雨（中等）",
    55: "毛毛雨（偏強）",
    56: "凍毛毛雨",
    57: "強凍毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "凍雨",
    67: "強凍雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    80: "短暫陣雨",
    81: "中度陣雨",
    82: "強陣雨",
    95: "雷陣雨",
    96: "雷雨伴隨小冰雹",
    99: "雷雨伴隨強冰雹",
}

US_INDICES = [
    ("道瓊工業指數", "^DJI"),
    ("標普 500 指數", "^GSPC"),
    ("那斯達克指數", "^IXIC"),
    ("費城半導體指數", "^SOX"),
]

TW_INDICES = [
    ("台灣加權指數", "^TWII"),
    ("台積電 (2330)", "2330.TW"),
]

AI_MODELS = [
    ("GPT（OpenAI）", '(OpenAI OR ChatGPT OR Codex OR "GPT-") (new OR update OR release OR launch OR reset OR quota OR token OR 新功能 OR 重置 OR 額度)'),
    ("Claude（Anthropic）", '(Anthropic OR Claude OR "Claude Code") (new OR update OR release OR launch OR reset OR quota OR token OR 新功能 OR 重置 OR 額度)'),
    ("Gemini（Google）", '(Google Gemini OR Antigravity Gemini) (new OR update OR release OR launch OR reset OR quota OR token OR 新功能 OR 重置 OR 額度)'),
    ("Qwen（阿里雲通義千問）", '(Qwen OR 通義千問 OR 千問) (new OR update OR release OR launch OR reset OR quota OR token OR 新功能 OR 重置 OR 額度)'),
    ("DeepSeek", 'DeepSeek (new OR update OR release OR launch OR reset OR quota OR token OR 新功能 OR 重置 OR 額度)'),
]


def http_get(url: str, params: Optional[dict] = None) -> requests.Response:
    headers = {"User-Agent": USER_AGENT}
    resp = requests.get(url, params=params, headers=headers, timeout=TIMEOUT)
    resp.raise_for_status()
    return resp


def clean_text(text: str) -> str:
    text = html.unescape(text or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def fetch_weather(name: str, lat: float, lon: float) -> Tuple[Optional[dict], Optional[str]]:
    url = "https://api.open-meteo.com/v1/forecast"
    params = {
        "latitude": lat,
        "longitude": lon,
        "current": "temperature_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m,relative_humidity_2m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,apparent_temperature_max,apparent_temperature_min,precipitation_probability_max",
        "timezone": "Asia/Taipei",
        "forecast_days": 1,
    }
    try:
        data = http_get(url, params=params).json()
        cur = data["current"]
        daily = data["daily"]
        code = int(daily["weather_code"][0])
        return (
            {
                "name": name,
                "condition": WMO_WEATHER_MAP.get(code, f"天氣代碼 {code}"),
                "temp_now": cur["temperature_2m"],
                "feels_now": cur["apparent_temperature"],
                "humidity": cur["relative_humidity_2m"],
                "wind_kmh": cur["wind_speed_10m"],
                "t_max": daily["temperature_2m_max"][0],
                "t_min": daily["temperature_2m_min"][0],
                "f_max": daily["apparent_temperature_max"][0],
                "f_min": daily["apparent_temperature_min"][0],
                "pop_max": daily["precipitation_probability_max"][0],
            },
            None,
        )
    except Exception as exc:
        return None, f"{name}：未搜尋到天氣資料（{exc}）"


def build_clothing_advice(weathers: List[dict]) -> str:
    if not weathers:
        return "未能取得氣溫資料，無法提供穿搭建議。"
    t_min = min(w["t_min"] for w in weathers)
    t_max = max(w["t_max"] for w in weathers)
    pop_max = max(w["pop_max"] for w in weathers)
    wind_max = max(w["wind_kmh"] for w in weathers)

    parts = []
    if t_min < 13:
        parts.append("氣溫偏冷，建議採洋蔥式穿法：發熱衣＋長袖毛衣／衛衣＋防風保暖厚外套或羽絨外套。")
    elif t_min < 18:
        parts.append("早晚偏涼、日夜有溫差，建議長袖薄衣／襯衫外搭防風薄外套、針織外套或連帽外套。")
    elif t_max >= 27:
        parts.append("白天偏熱，建議透氣短袖或薄長袖，進出冷氣房或傍晚可備一件極薄外搭。")
    else:
        parts.append("氣溫整體舒適，建議薄長袖或短袖搭配輕便外套，依室內外體感增減。")

    if pop_max >= 50:
        parts.append(f"今日最高降雨機率 {pop_max}%，**務必攜帶雨傘**，鞋子建議避開易濕透的帆布鞋。")
    elif pop_max >= 30:
        parts.append(f"今日最高降雨機率 {pop_max}%，建議**隨身帶折疊傘備用**。")
    else:
        parts.append(f"今日降雨機率不高（最高 {pop_max}%）。")

    if wind_max >= 20:
        parts.append("風勢較明顯，外套建議選防風材質。")
    return "".join(parts)


def fetch_yahoo_quote(label: str, symbol: str) -> Optional[dict]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote_plus(symbol)}"
    params = {"range": "5d", "interval": "1d"}
    try:
        data = http_get(url, params=params).json()
        result = data["chart"]["result"][0]
        closes = [c for c in result["indicators"]["quote"][0]["close"] if c is not None]
        meta = result["meta"]
        price = meta.get("regularMarketPrice") or (closes[-1] if closes else None)
        if len(closes) >= 2:
            prev_close = closes[-2]
            if price is not None and abs(price - closes[-1]) > 1e-6:
                prev_close = closes[-1]
        else:
            prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")
        if price is None or not prev_close:
            return None
        diff = price - prev_close
        pct = (diff / prev_close) * 100
        return {
            "label": label,
            "symbol": symbol,
            "price": price,
            "diff": diff,
            "pct": pct,
            "url": f"https://finance.yahoo.com/quote/{quote_plus(symbol)}",
        }
    except Exception:
        return None


def fetch_google_news(query: str, max_items: int = 3, hours_back: int = 48, lang: str = "zh-TW") -> List[dict]:
    if lang == "zh-TW":
        hl, gl, ceid = "zh-TW", "TW", "TW:zh-Hant"
    else:
        hl, gl, ceid = "en-US", "US", "US:en"
    url = (
        f"https://news.google.com/rss/search?q={quote_plus(query)}"
        f"&hl={hl}&gl={gl}&ceid={ceid}"
    )
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours_back)
    items: List[dict] = []
    try:
        xml_bytes = http_get(url).content
        root = ET.fromstring(xml_bytes)
        for item in root.findall(".//item"):
            title = clean_text(item.findtext("title", ""))
            link = clean_text(item.findtext("link", ""))
            pub_raw = clean_text(item.findtext("pubDate", ""))
            if not title or not link:
                continue
            pub_dt = None
            if pub_raw:
                try:
                    pub_dt = parsedate_to_datetime(pub_raw).astimezone(timezone.utc)
                except Exception:
                    pub_dt = None
            if pub_dt is not None and pub_dt < cutoff:
                continue
            source_el = item.find("source")
            source = clean_text(source_el.text) if source_el is not None and source_el.text else ""
            if source and title.endswith(f" - {source}"):
                title = title[: -(len(source) + 3)].strip()
            items.append(
                {
                    "title": title,
                    "link": link,
                    "source": source,
                    "pub_dt": pub_dt,
                }
            )
            if len(items) >= max_items:
                break
    except Exception:
        return []
    return items


def format_quote_line(q: dict) -> str:
    sign = "+" if q["diff"] >= 0 else ""
    emoji = "📈" if q["diff"] >= 0 else "📉"
    return (
        f"- {emoji} **[{q['label']}]({q['url']})**：`{q['price']:,.2f}`"
        f"（{sign}{q['diff']:,.2f} / {sign}{q['pct']:.2f}%）"
    )


def build_briefing_sections() -> List[str]:
    now_tw = datetime.now(TZ_TAIPEI)
    date_str = now_tw.strftime("%Y-%m-%d（%a）")

    # 1. 天氣預報與穿搭建議
    weather_lines = [f"## 🌤️ 晨間綜合簡報｜{date_str}", "", "### 1. 板橋、台北市天氣預報與穿搭建議"]
    fetched_weathers: List[dict] = []
    for name, lat, lon in LOCATIONS:
        w, err = fetch_weather(name, lat, lon)
        if w:
            fetched_weathers.append(w)
            weather_lines.append(
                f"- **{w['name']}**：{w['condition']}｜目前 `{w['temp_now']:.1f}°C`"
                f"（體感 `{w['feels_now']:.1f}°C`、濕度 `{w['humidity']}%`、風速 `{w['wind_kmh']} km/h`）\n"
                f"  今日氣溫 `{w['t_min']:.0f}–{w['t_max']:.0f}°C`（體感 `{w['f_min']:.0f}–{w['f_max']:.0f}°C`），"
                f"最高降雨機率 `{w['pop_max']}%`"
            )
        else:
            weather_lines.append(f"- {err}")
    weather_lines.append(f"- **穿搭建議**：{build_clothing_advice(fetched_weathers)}")

    # 2. 美股與台股動態（含參考來源連結）
    stock_lines = ["### 2. 美股與台股動態（含參考來源連結）"]
    us_quotes = [q for label, sym in US_INDICES if (q := fetch_yahoo_quote(label, sym))]
    stock_lines.append("**昨日美股收盤（最近交易日）：**")
    if us_quotes:
        for q in us_quotes:
            stock_lines.append(format_quote_line(q))
    else:
        stock_lines.append("- 未搜尋到美股收盤指數資料")

    us_news = fetch_google_news("美股 收盤 財經 大新聞", max_items=3, hours_back=36, lang="zh-TW")
    stock_lines.append("**美股重點新聞：**")
    if us_news:
        for n in us_news:
            src = f"（{n['source']}）" if n["source"] else ""
            stock_lines.append(f"- [{n['title']}]({n['link']}){src}")
    else:
        stock_lines.append("- 未搜尋到近期美股重大新聞")

    tw_quotes = [q for label, sym in TW_INDICES if (q := fetch_yahoo_quote(label, sym))]
    stock_lines.append("**台股近期盤勢：**")
    if tw_quotes:
        for q in tw_quotes:
            stock_lines.append(format_quote_line(q))
    else:
        stock_lines.append("- 未搜尋到台股指數資料（若遇假日可能休市）")

    tw_news = fetch_google_news("台股 盤勢 台積電 新聞", max_items=3, hours_back=36, lang="zh-TW")
    stock_lines.append("**台股重點新聞：**")
    if tw_news:
        for n in tw_news:
            src = f"（{n['source']}）" if n["source"] else ""
            stock_lines.append(f"- [{n['title']}]({n['link']}){src}")
    else:
        stock_lines.append("- 未搜尋到近期台股重大新聞")

    # 3. AI 模型新消息彙整
    ai_lines = ["### 3. AI 模型新消息彙整（過去 48 小時）"]
    for display_name, query in AI_MODELS:
        hits = fetch_google_news(query, max_items=2, hours_back=48, lang="en")
        if hits:
            ai_lines.append(f"**{display_name}：**")
            for h in hits:
                src = f"（{h['source']}）" if h["source"] else ""
                ai_lines.append(f"- [{h['title']}]({h['link']}){src}")
        else:
            ai_lines.append(f"- **{display_name}**：未搜尋到相關資料（近期無新消息）")

    return [
        "\n".join(weather_lines),
        "\n".join(stock_lines),
        "\n".join(ai_lines),
    ]


def chunk_message(text: str, limit: int = 1900) -> List[str]:
    if len(text) <= limit:
        return [text]
    chunks: List[str] = []
    cur = ""
    for line in text.splitlines(keepends=True):
        if len(cur) + len(line) > limit:
            if cur:
                chunks.append(cur.rstrip())
                cur = ""
            if len(line) > limit:
                for i in range(0, len(line), limit):
                    chunks.append(line[i : i + limit])
            else:
                cur = line
        else:
            cur += line
    if cur.strip():
        chunks.append(cur.rstrip())
    return chunks


def send_to_discord(webhook_url: str, sections: List[str]) -> None:
    for section in sections:
        for chunk in chunk_message(section):
            payload = {
                "username": "晨間簡報機器人",
                "content": chunk,
                "flags": 4,  # SUPPRESS_EMBEDS，避免大量新聞連結預覽洗版
            }
            resp = requests.post(webhook_url, json=payload, timeout=TIMEOUT)
            resp.raise_for_status()


def main() -> int:
    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook_url:
        print("錯誤：請先設定環境變數 DISCORD_WEBHOOK_URL", file=sys.stderr)
        return 1
    sections = build_briefing_sections()
    send_to_discord(webhook_url, sections)
    print("已成功發送今日晨間簡報至 Discord。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
