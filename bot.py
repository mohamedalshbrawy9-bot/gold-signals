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
    if not fast or not slow or len(fast["close"]) < EMA_PERIOD + 20 \
            or len(slow["close"]) < EMA_PERIOD + 5:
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
    if s:
        side, entry, sl, tp, risk = s
        sig = (f"إشارة {side}: دخول {entry:.2f}، وقف {sl:.2f}، "
               f"هدف {tp:.2f}، مخاطرة {risk:.2f}$.")
    else:
        sig = "مفيش إشارة دلوقتي، المطلوب تعليق عام على الوضع."
    prompt = (
        f"إنت محلل أسواق بتتكلم مصري. الأصل: {name}.\n"
        f"السعر: {a['price']:.2f}\n"
        f"اتجاه فريم 15 دقيقة: {a['trend_fast']}، اتجاه فريم الساعة: {a['trend_slow']}\n"
        f"RSI: {a['rsi']:.0f}، ATR: {a['atr']:.2f}\n"
        f"هيستوجرام MACD السابق: {a['hist_prev']:.3f}، الحالي: {a['hist_now']:.3f}\n"
        f"{sig}\n\n"
        "اكتب في سطرين بس: رأيك (موافق / متحفظ / ضد) وسبب واحد واضح، "
        "وأهم مخاطرة. كن صريح ومتأكدش لو الأرقام مش بتدعم. "
        "مفيش توقعات مضمونة ومفيش نصيحة مالية."
    )
    try:
        r = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent",
            headers={"x-goog-api-key": GEMINI_API_KEY},
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=40,
        )
        data = r.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
        return f"\n\n🤖 رأي الذكاء الاصطناعي:\n{text}"
    except Exception as e:
        print("Gemini error:", e)
        return ""


def is_fresh(candle_time):
    opened = datetime.strptime(candle_time, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    age = datetime.now(timezone.utc) - (opened + timedelta(minutes=15))
    return timedelta(0) <= age < timedelta(minutes=14)


def send(text):
    r = requests.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
        data={"chat_id": CHAT_ID, "text": text}, timeout=15,
    )
    if not r.ok:
        print("Telegram error:", r.text)


def main():
    for name, td in SYMBOLS.items():
        try:
            a = analyze(td)
            if not a:
                print(f"مفيش بيانات لـ {name}")
                continue

            if MANUAL:
                send(
                    f"🧪 تجربة يدوية\n📊 {name}\n"
                    f"آخر شمعة: {a['time']}\n"
                    f"السعر: {a['price']:.2f}\n"
                    f"اتجاه 15د: {a['trend_fast']} | اتجاه ساعة: {a['trend_slow']}\n"
                    f"RSI: {a['rsi']:.0f} | ATR: {a['atr']:.2f}"
                    + ai_note(name, a)
                )
                continue

            s = get_signal(a)
            if s is None or not is_fresh(a["time"]):
                print(f"{name}: مفيش إشارة")
                continue
            side, entry, sl, tp, risk = s
            send(
                f"{'🟢' if side == 'BUY' else '🔴'} {side} {name}\n"
                f"الدخول: {entry:.2f}\n"
                f"وقف الخسارة: {sl:.2f}\n"
                f"الهدف: {tp:.2f}\n"
                f"المخاطرة: {risk:.2f}$\n"
                f"RSI: {a['rsi']:.0f} | اتجاه الساعة: {a['trend_slow']}"
                + ai_note(name, a, s)
            )
        except Exception as e:
            print(f"خطأ في {name}: {e}")


if __name__ == "__main__":
    main()
