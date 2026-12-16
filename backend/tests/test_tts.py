

def _tone(seconds, hz, amp, rate=24000):
    import math
    return [int(amp * math.sin(2 * math.pi * hz * i / rate)) for i in range(int(seconds * rate))]


def _pcm(*chunks):
    import struct
    flat = [v for c in chunks for v in c]
    return struct.pack(f"<{len(flat)}h", *flat)


def test_trailing_noise_burst_of_the_voice_model_is_cut():
    import random
    from app import tts
    rnd = random.Random(1)
    speech = _tone(2.0, 220, 9000)
    noise = [rnd.choice((-32767, 32767, 20000, -15000)) for _ in range(int(0.17 * 24000))]
    cut = tts.trim_tail(_pcm(speech, [0] * int(0.23 * 24000), noise))
    assert abs(len(cut) / 2 / 24000 - 2.06) < 0.1                   # הדיבור ועוד שתיקה קצרה
    # כמו בהקלטות האמיתיות: בתוך הפרץ עצמו יש רגעים שקטים קצרים, והשתיקה שלפניו אינה אפס מוחלט
    hiss = [rnd.randint(-8, 8) for _ in range(int(0.23 * 24000))]
    broken = noise[:1200] + [0] * 600 + noise[1200:2600] + [0] * 500 + noise[2600:]
    cut = tts.trim_tail(_pcm(speech, hiss, broken))
    assert abs(len(cut) / 2 / 24000 - 2.06) < 0.1
    # מילה אחרונה אמיתית אחרי הפסקה נשארת
    word = _pcm(speech, [0] * int(0.2 * 24000), _tone(0.25, 180, 8000))
    assert tts.trim_tail(word) == word
    # סוף רגיל, הקלטה קצרה מאוד, והמשך ארוך אחרי שתיקה: בלי שינוי
    plain = _pcm(speech)
    assert tts.trim_tail(plain) == plain and tts.trim_tail(b"\x00" * 100) == b"\x00" * 100
    long_end = _pcm(speech, [0] * int(0.3 * 24000), _tone(0.6, 3800, 32767))
    assert tts.trim_tail(long_end) == long_end


def _voice(seconds, amp=22000, rate=24000):
    """דמוי דיבור בעוצמה אמיתית: שיאים של כ-65% מהמרב, כמו שנמדד."""
    import array, math
    return array.array("h", (int(amp * math.sin(2 * math.pi * 170 * i / rate) * (0.6 + 0.4 * math.sin(2 * math.pi * 3 * i / rate)))
                             for i in range(int(seconds * rate))))


def test_saturated_burst_right_after_the_last_word_is_cut():
    """הדפוס שנמדד בשרת: דעיכה, 60 אלפיות שנייה שקט, 50 רווי, 20 שקט, 110 רווי ודועך."""
    import array, random
    from app import tts
    rate = 24000
    random.seed(3)
    noise = lambda ms, top: array.array("h", (random.choice((-1, 1)) * random.randint(int(top * 0.5), top)
                                              for _ in range(rate * ms // 1000)))
    speech = _voice(3.0)
    decay = array.array("h", (int(v * (1 - i / 2400)) for i, v in enumerate(_voice(0.1))))
    hush = noise(60, 400)
    burst = noise(50, 32767) + noise(20, 600) + noise(60, 32767) + noise(50, 15000)
    pcm = (speech + decay + hush + burst).tobytes()
    kept = array.array("h"); kept.frombytes(tts.trim_tail(pcm))
    assert len(speech) + len(decay) - 300 <= len(kept) <= len(speech) + len(decay) + len(hush)
    assert max(abs(v) for v in kept[-360:]) < 5000                   # הפרץ לא נשאר, גם לא החלק השני שלו
    hiss = noise(80, 2400)                                           # רחש חלש לפני הפרץ: יורד גם הוא
    kept = array.array("h"); kept.frombytes(tts.trim_tail((speech + decay + noise(40, 60) + hiss + burst).tobytes()))
    assert len(speech) + len(decay) <= len(kept) <= len(speech) + len(decay) + rate * 45 // 1000
    clean = (speech + decay).tobytes()                               # הקלטה בלי פרץ
    assert tts.trim_tail(clean) == clean
    loud_word = (speech + hush + _voice(0.25, amp=28500)).tobytes()  # מילה אחרונה חזקה (87%) אחרי הפסקה
    assert tts.trim_tail(loud_word) == loud_word
    soft_end = array.array("h", (v // 5 for v in _voice(0.07)))      # סוף מילה שקט (כ-15%) נשמר
    kept = array.array("h"); kept.frombytes(tts.trim_tail((speech + soft_end + hush + burst).tobytes()))
    assert len(kept) >= len(speech) + len(soft_end)
    shout = (_voice(3.0, amp=32767)).tobytes()                       # דיבור שמגיע לשיא, בלי שקט לפני
    assert tts.trim_tail(shout) == shout
