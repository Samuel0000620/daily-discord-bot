#!/usr/bin/env python3
"""
每日 09:00 晨間綜合簡報 Discord Webhook 推播程式（含內文抓取 + 專家觀點統整 + 重要消息置頂）

功能：
1. 新北市板橋區、台北市當日天氣預報與穿搭建議（Open-Meteo，免 API Key）
2. 昨日美股四大指數（道瓊 / 標普 500 / 那斯達克 / 費半）、台股加權指數與台積電（Yahoo Finance）
3. 鎖定主流財經媒體（經濟日報 / 工商時報 / 鉅亨網 / 中央社 / 自由財經 / Yahoo 股市），
   並實際嘗試抓取新聞內文段落，交給 Gemini 整理出「關鍵事件＋盤勢影響＋專家/法人觀點」（附可點擊連結）
4. 過去 48 小時 AI 模型最新消息（GPT、Claude、Gemini、Qwen、DeepSeek）；
   若有「Token／額度免費重置」或「訂閱制度／價格異動」，會自動置頂在最上方，再列出其他新消息；
   搜不到時明確報備「未搜尋到相關資料」。
5. 自動依 Discord 字數上限分段發送至指定 Webhook

使用環境變數：
  DISCORD_WEBHOOK_URL  (必填) Discord 頻道 Webhook 網址
  GEMINI_API_KEY       (選填，強烈建議) Google AI Studio 免費 API Key，用來產生繁中重點統整
  GEMINI_MODEL         (選填) 預設為 gemini-2.5-flash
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
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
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

# 優先鎖定有實質盤勢/法人/總經內容的主流媒體，排除空泛標題的部落格或廣告文
US_STOCK_QUERY = (
    '(美股 收盤 OR 美股 盤後) (費半 OR 標普 OR 那斯達克 OR 美債 OR 聯準會 OR 輝達 OR 台積電ADR) '
    '(site:cnyes.com OR site:money.udn.com OR site:ctee.com.tw OR site:cna.com.tw OR site:ec.ltn.com.tw OR site:tw.stock.yahoo.com) '
    '-site:vocus.cc'
)

TW_STOCK_QUERY = (
    '(台股 收盤 OR 台股 盤勢 OR 台股 法人 OR 台股 展望) (台積電 OR 外資 OR 加權指數 OR 投信 OR 記憶體 OR AI) '
    '(site:cnyes.com OR site:money.udn.com OR site:ctee.com.tw OR site:cna.com.tw OR site:ec.ltn.com.tw OR site:tw.stock.yahoo.com) '
    '-site:vocus.cc'
)

BLOCKED_SOURCES = {"vocus", "方格子", "pixnet", "痞客邦", "dcard", "ptt", "mobile01"}

AI_SEARCH_SUFFIX = (
    '(new OR update OR release OR launch OR reset OR quota OR token OR '
    'subscription OR pricing OR plan OR tier OR limit OR free OR '
    '新功能 OR 重置 OR 額度 OR 訂閱 OR 方案 OR 價格 OR 降價 OR 漲價 OR 免費)'
)

AI_MODELS = [
    ("GPT（OpenAI）", f'(OpenAI OR ChatGPT OR Codex OR "GPT-") {AI_SEARCH_SUFFIX}'),
    ("Claude（Anthropic）", f'(Anthropic OR Claude OR "Claude Code") {AI_SEARCH_SUFFIX}'),
    ("Gemini（Google）", f'(Google Gemini OR Antigravity Gemini) {AI_SEARCH_SUFFIX}'),
    ("Qwen（阿里雲通義千問）", f'(Qwen OR 通義千問 OR 千問) {AI_SEARCH_SUFFIX}'),
    ("DeepSeek", f'DeepSeek {AI_SEARCH_SUFFIX}'),
]

PIN_KEYWORDS_RE = re.compile(
    r"(reset|quota|token|subscri|pricing|price|billing|plan\b|tier\b|rate\s*limit|usage\s*limit|"
    r"free\s*tier|credit|double\s*usage|重置|額度|訂閱|方案|定價|價格|漲價|降價|免費|限額|計費)",
    re.IGNORECASE,
)


def http_get(url: str, params: Optional[dict] = None, allow_redirects: bool = True) -> requests.Response:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    resp = requests.get(
        url,
        params=params,
        headers=headers,
        timeout=TIMEOUT,
        allow_redirects=allow_redirects,
    )
    resp.raise_for_status()
    return resp


def clean_text(text: str) -> str:
    text = html.unescape(text or "")
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def fetch_article_excerpt(url: str, max_chars: int = 1200) -> str:
    """
    嘗試追蹤連結並擷取新聞內文的 <p> 段落文字，讓 Gemini 能真正讀到內容與專家分析，
    而不是只看空泛標題猜測。失敗或被擋時回傳空字串。
    """
    try:
        resp = http_get(url)
        final_url = resp.url or ""
        # Google News 有時無法直接 redirect 到原站，此時放棄抓取
        if "news.google.com" in final_url:
            return ""
        content_type = resp.headers.get("Content-Type", "")
        if "html" not in content_type.lower():
            return ""

        raw_html = resp.text
        # 移除 script / style / noscript
        raw_html = re.sub(r"<(script|style|noscript|header|footer|nav)[^>]*>.*?</\1>", " ", raw_html, flags=re.S | re.I)
        paragraphs = re.findall(r"<p[^>]*>(.*?)</p>", raw_html, flags=re.S | re.I)
        useful: List[str] = []
        total_len = 0
        for p in paragraphs:
            t = clean_text(p)
            # 跳過太短的按鈕/版權文字
            if len(t) < 25:
                continue
            if any(skip in t for skip in ("Copyright", "版權所有", "訂閱電子報", "免費註冊", "Cookies")):
                continue
            useful.append(t)
            total_len += len(t)
            if total_len >= max_chars:
                break
        return "\n".join(useful)[:max_chars]
    except Exception:
        return ""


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
    params = {"range": "10d", "interval": "1d"}
    try:
        data = http_get(url, params=params).json()
        result = data["chart"]["result"][0]
        meta = result["meta"]
        raw_closes = result["indicators"]["quote"][0]["close"]
        closes = [float(c) for c in raw_closes if c is not None]
        if not closes:
            return None

        price = float(meta.get("regularMarketPrice") or closes[-1])

        if len(closes) >= 2:
            if abs(price - closes[-1]) / max(abs(price), 1.0) < 0.0005:
                prev_close = closes[-2]
            else:
                prev_close = closes[-1]
        else:
            prev_close = float(meta.get("previousClose") or meta.get("chartPreviousClose") or 0)

        if not prev_close:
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


def fetch_google_news(
    query: str,
    max_items: int = 4,
    hours_back: int = 48,
    lang: str = "zh-TW",
    fetch_body: bool = False,
) -> List[dict]:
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
    seen_titles: set = set()
    try:
        xml_bytes = http_get(url).content
        root = ET.fromstring(xml_bytes)
        for item in root.findall(".//item"):
            title = clean_text(item.findtext("title", ""))
            link = clean_text(item.findtext("link", ""))
            desc = clean_text(item.findtext("description", ""))
            pub_raw = clean_text(item.findtext("pubDate", ""))
            if not title or not link:
                continue

            source_el = item.find("source")
            source = clean_text(source_el.text) if source_el is not None and source_el.text else ""
            if source.lower() in BLOCKED_SOURCES or any(b in source.lower() for b in BLOCKED_SOURCES):
                continue

            if source and title.endswith(f" - {source}"):
                title = title[: -(len(source) + 3)].strip()

            norm_key = re.sub(r"\W+", "", title.lower())[:24]
            if norm_key in seen_titles:
                continue
            seen_titles.add(norm_key)

            pub_dt = None
            if pub_raw:
                try:
                    pub_dt = parsedate_to_datetime(pub_raw).astimezone(timezone.utc)
                except Exception:
                    pub_dt = None
            if pub_dt is not None and pub_dt < cutoff:
                continue

            body_excerpt = fetch_article_excerpt(link) if fetch_body else ""
            items.append(
                {
                    "title": title,
                    "desc": desc[:300],
                    "body": body_excerpt,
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


def summarize_with_gemini(
    api_key: str,
    us_news: List[dict],
    tw_news: List[dict],
    ai_hits: Dict[str, List[dict]],
) -> Optional[Tuple[str, str]]:
    """
    呼叫 Google Gemini API，依據抓到的新聞標題與內文摘要，整理出有深度的
    「關鍵事件＋盤勢影響＋專家/法人觀點」，並將 Token 免費重置/訂閱異動置頂。
    """
    model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    endpoint = (
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    )

    def pack_news(items: List[dict]) -> str:
        if not items:
            return "（無資料）"
        lines = []
        for idx, n in enumerate(items, 1):
            src = n["source"] or "新聞"
            body_part = f"\n   內文節錄：{n['body']}" if n.get("body") else ""
            lines.append(
                f"{idx}. 標題：{n['title']}｜來源：{src}｜連結：{n['link']}{body_part}"
            )
        return "\n".join(lines)

    ai_block_parts = []
    for name, hits in ai_hits.items():
        ai_block_parts.append(f"[{name}]\n{pack_news(hits)}")
    ai_block = "\n\n".join(ai_block_parts)

    prompt = f"""你是專業的財經與科技晨報主編，請根據以下抓到的**新聞標題與內文節錄**，用**繁體中文**產出高資訊密度的重點分析。

嚴格規則：
1. **禁止只改寫或重複標題！** 必須清楚說出「發生了什麼具體事件／數據（例如漲跌幅、殖利率、法人買賣超、政策或技術事件）」、「**對盤勢走向的影響或專家／分析師觀點**」。
2. **過濾空泛文章**：如果某則新聞沒有任何實質數據或事件（純屬「XX當週盤勢解析」這種空洞標題，且沒有抓到內文），請直接略過不要寫進去。
3. **不編造未出現的數字或專家名**：只能根據提供的標題與內文節錄整合；如果資料不足以推導專家觀點，就聚焦在標題與內文實際提到的市場因果。
4. 英文新聞請翻譯並統整成自然的繁體中文。
5. **每一則提到的重點後面務必附上 Markdown 可點擊來源連結** `[來源名稱](完整原始連結)`，不可修改或編造網址。
6. **AI 置頂規則**：只要有任何新聞提到「Token／額度免費重置、加倍優惠」或「訂閱制度、方案等級、收費價格更改」，必須優先放在 `**📌 置頂快訊（Token 免費重置／訂閱制度異動）**` 下方；如果都沒有，請寫「- 今日無 Token 免費重置或訂閱制度異動」。
7. 若某 AI 模型標示「（無資料）」，必須明確寫「未搜尋到相關資料（近期無新消息）」。
8. 請嚴格用 `===AI===` 分隔「美台股」與「AI 模型」，不要有多餘開場白或結語。

【美股重點新聞】
{pack_news(us_news)}

【台股重點新聞】
{pack_news(tw_news)}

【AI 模型過去 48 小時新聞】
{ai_block}

輸出格式：
**美股大新聞與走向分析：**
- **事件關鍵字**：具體事件與影響走向（含法人/分析師觀點） [來源](原始連結)

**台股大新聞與走向分析：**
- **事件關鍵字**：具體事件與影響走向（含法人/分析師觀點） [來源](原始連結)
===AI===
**📌 置頂快訊（Token 免費重置／訂閱制度異動）：**
- **模型名稱**：精簡說明 [來源](原始連結)（若無則寫「今日無 Token 免費重置或訂閱制度異動」）

**其他模型動態：**
- **GPT（OpenAI）**：精簡說明 [來源](原始連結)（若無資料則寫未搜尋到相關資料）
- **Claude（Anthropic）**：...
- **Gemini（Google）**：...
- **Qwen（阿里雲通義千問）**：...
- **DeepSeek**：...
"""

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2},
    }
    try:
        resp = requests.post(
            endpoint,
            params={"key": api_key},
            json=payload,
            timeout=35,
        )
        resp.raise_for_status()
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
        if "===AI===" in text:
            stock_md, ai_md = text.split("===AI===", 1)
            return stock_md.strip(), ai_md.strip()
        return text, ""
    except Exception as exc:
        print(f"警告：Gemini 統整失敗，將改用原始連結列表（{exc}）", file=sys.stderr)
        return None


def is_pinned_ai_news(item: dict) -> bool:
    haystack = f"{item.get('title', '')} {item.get('desc', '')}"
    return bool(PIN_KEYWORDS_RE.search(haystack))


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

    # 2. 抓取美台股指數與主流財經媒體新聞（含嘗試抓取內文）
    us_quotes = [q for label, sym in US_INDICES if (q := fetch_yahoo_quote(label, sym))]
    tw_quotes = [q for label, sym in TW_INDICES if (q := fetch_yahoo_quote(label, sym))]

    us_news = fetch_google_news(US_STOCK_QUERY, max_items=5, hours_back=36, lang="zh-TW", fetch_body=True)
    if not us_news:
        us_news = fetch_google_news("美股 收盤 費半 標普 -site:vocus.cc", max_items=5, hours_back=36, lang="zh-TW", fetch_body=True)

    tw_news = fetch_google_news(TW_STOCK_QUERY, max_items=5, hours_back=36, lang="zh-TW", fetch_body=True)
    if not tw_news:
        tw_news = fetch_google_news("台股 收盤 盤勢 外資 台積電 -site:vocus.cc", max_items=5, hours_back=36, lang="zh-TW", fetch_body=True)

    # 3. 抓取五大 AI 模型新聞（含內文）
    ai_hits: Dict[str, List[dict]] = {}
    for display_name, query in AI_MODELS:
        ai_hits[display_name] = fetch_google_news(query, max_items=4, hours_back=48, lang="en", fetch_body=True)

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    summarized = summarize_with_gemini(api_key, us_news, tw_news, ai_hits) if api_key else None

    stock_lines = ["### 2. 美股與台股動態（含參考來源連結）"]
    stock_lines.append("**昨日美股收盤（最近交易日）：**")
    if us_quotes:
        for q in us_quotes:
            stock_lines.append(format_quote_line(q))
    else:
        stock_lines.append("- 未搜尋到美股收盤指數資料")

    stock_lines.append("**台股近期盤勢：**")
    if tw_quotes:
        for q in tw_quotes:
            stock_lines.append(format_quote_line(q))
    else:
        stock_lines.append("- 未搜尋到台股指數資料（若遇假日可能休市）")

    ai_lines = ["### 3. AI 模型新消息彙整（過去 48 小時）"]

    if summarized:
        stock_md, ai_md = summarized
        stock_lines.append("")
        stock_lines.append(stock_md)
        if ai_md:
            ai_lines.append(ai_md)
        else:
            ai_lines.append("未搜尋到相關統整結果")
    else:
        stock_lines.append("**美股重點新聞：**")
        if us_news:
            for n in us_news:
                src = f"（{n['source']}）" if n["source"] else ""
                stock_lines.append(f"- [{n['title']}]({n['link']}){src}")
        else:
            stock_lines.append("- 未搜尋到近期美股重大新聞")

        stock_lines.append("**台股重點新聞：**")
        if tw_news:
            for n in tw_news:
                src = f"（{n['source']}）" if n["source"] else ""
                stock_lines.append(f"- [{n['title']}]({n['link']}){src}")
        else:
            stock_lines.append("- 未搜尋到近期台股重大新聞")

        pinned_items: List[Tuple[str, dict]] = []
        regular_hits: Dict[str, List[dict]] = {}
        for display_name, hits in ai_hits.items():
            regular_hits[display_name] = []
            for h in hits:
                if is_pinned_ai_news(h):
                    pinned_items.append((display_name, h))
                else:
                    regular_hits[display_name].append(h)

        ai_lines.append("**📌 置頂快訊（Token 免費重置／訂閱制度異動）：**")
        if pinned_items:
            for model_name, h in pinned_items:
                src = f"（{h['source']}）" if h["source"] else ""
                ai_lines.append(f"- **{model_name}**：[{h['title']}]({h['link']}){src}")
        else:
            ai_lines.append("- 今日無 Token 免費重置或訂閱制度異動")

        ai_lines.append("")
        ai_lines.append("**其他模型動態：**")
        for display_name, hits in regular_hits.items():
            if hits:
                ai_lines.append(f"**{display_name}：**")
                for h in hits:
                    src = f"（{h['source']}）" if h["source"] else ""
                    ai_lines.append(f"- [{h['title']}]({h['link']}){src}")
            elif not any(m == display_name for m, _ in pinned_items):
                ai_lines.append(f"- **{display_name}**：未搜尋到相關資料（近期無新消息）")
        if not api_key:
            ai_lines.append("\n> 💡 提示：目前未設定 `GEMINI_API_KEY`，因此只顯示新聞標題與連結；在 GitHub Secrets 加入免費的 `GEMINI_API_KEY` 即可自動產生繁中重點統整。")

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
                "flags": 4,  # SUPPRESS_EMBEDS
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
