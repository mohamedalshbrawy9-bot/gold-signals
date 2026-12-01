import os
from datetime import datetime, timezone, timedelta

import requests

BOT_TOKEN = os.environ["BOT_TOKEN"]
TWELVE_API_KEY = os.environ["TWELVE_API_KEY"]
CHAT_ID = os.environ["CHAT_ID"]
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = "gemini-flash-latest"
MANUAL = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"

SYMBOLS = {
    "XAUUSD (ذهب)": "XAU/USD",
    "BTCUSD (بيتكوين)": "BTC/USD",
}

EMA_PERIOD = 200
MACD_FAST, MACD_SLOW, MACD_SIGNAL = 12, 26, 9
SWING_LOOKBACK = 10
RR = 2.0


def ema(values, span):
    k = 2 / (span + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def rsi(closes, period=14):
    gains, losses = [0.0], [0.0]
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0))
        losses.append(max(-d, 0))
    ag = sum(gains[1:period + 1]) / period
    al = sum(losses[1:period + 1]) / period
    for i in range(period + 1, len(closes)):
        ag = (ag * (period - 1) + gains[i]) / period
        al = (al * (period - 1) + losses[i]) / period
    if al == 0:
        return 100.0
    return 100 - 100 / (1 + ag / al)


def atr(highs, lows, closes, period=14):
    trs = []
    for i in range(1, len(closes)):
        trs.append(max(highs[i] - lows[i],
                       abs(highs[i] - closes[i - 1]),
                       abs(lows[i] - closes[i - 1])))
    a = sum(trs[:period]) / period
    for t in trs[period:]:
        a = (a * (period - 1) + t) / period
    return a


def fetch(symbol, interval, size=400):
    r = requests.get(
        "https://api.twelvedata.com/time_series",
        params={"symbol": symbol, "interval": interval,
                "outputsize": size, "order": "ASC",
                "timezone": "UTC", "apikey": TWELVE_API_KEY},
        timeout=30,
    )
    data = r.json()
    if "values" not in data:
        print("Twelve Data error:", data.get("message", data))
        return None
    rows = data["values"][:-1]
    return {
        "time": [x["datetime"] for x in rows],
        "high": [float(x["high"]) for x in rows],
        "low": [float(x["low"]) for x in rows],
        "close": [float(x["close"]) for x in rows],
    }


def analyze(td_symbol):
    fast = fetch(td_symbol, "15min")
    slow = fetch(td_symbol, "1h")
    if not fast or not slow:
        return None
    if len(fast["close"]) < EMA_PERIOD + 20:
        return None
    if len(slow["close"]) < EMA_PERIOD + 5:
        return None

    c = fast["close"]
    e = ema(c, EMA_PERIOD)
    macd = [a - b for a, b in zip(ema(c, MACD_FAST), ema(c, MACD_SLOW))]
    sig = ema(macd, MACD_SIGNAL)
    hist = [m - s for m, s in zip(macd, sig)]
    slow_ema = ema(slow["close"], EMA_PERIOD)
    return {
        "time": fast["time"][-1],
        "price": c[-1],
        "macd": macd[-1],
        "hist_prev": hist[-2],
        "hist_now": hist[-1],
        "rsi": rsi(c),
        "atr": atr(fast["high"], fast["low"], c),
        "swing_low": min(fast["low"][-SWING_LOOKBACK:]),
        "swing_high": max(fast["high"][-SWING_LOOKBACK:]),
        "trend_fast": "صاعد" if c[-1] > e[-1] else "هابط",
        "trend_slow": "صاعد" if slow["close"][-1] > slow_ema[-1] else "هابط",
    }


def get_signal(a):
    price = a["price"]
    side = None
    if (a["trend_fast"] == "صاعد" and a["trend_slow"] == "صاعد"
            and a["hist_prev"] <= 0 < a["hist_now"] and a["macd"] < 0):
        side = "BUY"
    elif (a["trend_fast"] == "هابط" and a["trend_slow"] == "هابط"
          and a["hist_prev"] >= 0 > a["hist_now"] and a["macd"] > 0):
        side = "SELL"
    if side is None:
        return None
    if side == "BUY":
        sl = a["swing_low"]
        risk = price - sl
        tp = price + RR * risk
    else:
        sl = a["swing_high"]
        risk = sl - price
        tp = price - RR * risk
    if risk < 0.5 * a["atr"]:
        return None
    return side, price, sl, tp, risk


def ai_note(name, a, s=None):
    """رأي Gemini. لو حصل أي خطأ بيرجع نص فاضي والإشارة تتبعت عادي."""
    if not GEMINI_API_KEY:
        return ""

    price = "%.2f" % a["price"]
    rsi_v = "%.0f" % a["rsi"]
    atr_v = "%.2f" % a["atr"]
    h_prev = "%.3f" % a["hist_prev"]
    h_now = "%.3f" % a["hist_now"]

    if s:
        side, entry, sl, tp, risk = s
        sig = "إشارة " + side
        sig += " | دخول " + ("%.2f" % entry)
        sig += " | وقف " + ("%.2f" % sl)
        sig += " | هدف " + ("%.2f" % tp)
        sig += " | مخاطرة " + ("%.2f" % risk)
    else:
        sig = "مفيش إشارة دلوقتي، المطلوب تعليق عام على الوضع."

    lines = [
        "إنت محلل أسواق بتتكلم مصري.",
        "الأصل: " + name,
        "السعر: " + price,
        "اتجاه فريم 15 دقيقة: " + a["trend_fast"],
        "اتجاه فريم الساعة: " + a["trend_slow"],
        "RSI: " + rsi_v + " | ATR: " + atr_v,
        "MACD هيستوجرام سابق: " + h_prev + " | حالي: " + h_now,
        sig,
        "",
        "اكتب في سطرين بس: رأيك (موافق / متحفظ / ضد) وسبب واحد واضح،",
        "وأهم مخاطرة. كن صريح ومتأكدش لو الأرقام مش بتدعم.",
        "مفيش توقعات مضمونة ومفيش نصيحة مالية.",
    ]
    prompt = "\n".join(lines)

    url = ("https://generativelanguage.googleapis.com/v1beta/models/"
           + GEMINI_MODEL + ":generateContent")
    try:
        r = requests.post(
            url,
            headers={"x-goog-api-key": GEMINI_API_KEY},
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=120,
        )
        data = r.json()
        if "candidates" not in data:
            print("Gemini bad reply:", r.status_code, str(data)[:300])
            return ""
        text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
        return "\n\n🤖 رأي الذكاء الاصطناعي:\n" + text
    except Exception as e:
        print("Gemini error:", e)
        return ""


def is_fresh(candle_time):
    opened = datetime.strptime(candle_time, "%Y-%m-%d %H:%M:%S")
    opened = opened.replace(tzinfo=timezone.utc)
    closed = opened + timedelta(minutes=15)
    age = datetime.now(timezone.utc) - closed
    return timedelta(0) <= age < timedelta(minutes=14)


def send(text):
    r = requests.post(
        "https://api.telegram.org/bot" + BOT_TOKEN + "/sendMessage",
        data={"chat_id": CHAT_ID, "text": text}, timeout=15,
    )
    if not r.ok:
        print("Telegram error:", r.text)


def main():
    for name, td in SYMBOLS.items():
        try:
            a = analyze(td)
            if not a:
                print("مفيش بيانات لـ", name)
                continue

            if MANUAL:
                msg = "🧪 تجربة يدوية\n"
                msg += "📊 " + name + "\n"
                msg += "آخر شمعة: " + a["time"] + "\n"
                msg += "السعر: " + ("%.2f" % a["price"]) + "\n"
                msg += "اتجاه 15د: " + a["trend_fast"]
                msg += " | اتجاه ساعة: " + a["trend_slow"] + "\n"
                msg += "RSI: " + ("%.0f" % a["rsi"])
                msg += " | ATR: " + ("%.2f" % a["atr"])
                msg += ai_note(name, a)
                send(msg)
                continue

            s = get_signal(a)
            if s is None or not is_fresh(a["time"]):
                print(name, ": مفيش إشارة")
                continue
            side, entry, sl, tp, risk = s
            icon = "🟢" if side == "BUY" else "🔴"
            msg = icon + " " + side + " " + name + "\n"
            msg += "الدخول: " + ("%.2f" % entry) + "\n"
            msg += "وقف الخسارة: " + ("%.2f" % sl) + "\n"
            msg += "الهدف: " + ("%.2f" % tp) + "\n"
            msg += "المخاطرة: " + ("%.2f" % risk) + "$\n"
            msg += "RSI: " + ("%.0f" % a["rsi"])
            msg += " | اتجاه الساعة: " + a["trend_slow"]
            msg += ai_note(name, a, s)
            send(msg)
        except Exception as e:
            print("خطأ في", name, ":", e)


if __name__ == "__main__":
    main()
