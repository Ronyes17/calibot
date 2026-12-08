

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
    assert abs(len(cut) / 2 / 24000 - 2.06) < 0.02                   # הדיבור ועוד שתיקה קצרה
    # כמו בהקלטות האמיתיות: בתוך הפרץ עצמו יש רגעים שקטים קצרים, והשתיקה שלפניו אינה אפס מוחלט
    hiss = [rnd.randint(-8, 8) for _ in range(int(0.23 * 24000))]
    broken = noise[:1200] + [0] * 600 + noise[1200:2600] + [0] * 500 + noise[2600:]
    cut = tts.trim_tail(_pcm(speech, hiss, broken))
    assert abs(len(cut) / 2 / 24000 - 2.06) < 0.02
    # מילה אחרונה אמיתית אחרי הפסקה נשארת
    word = _pcm(speech, [0] * int(0.2 * 24000), _tone(0.25, 180, 8000))
    assert tts.trim_tail(word) == word
    # סוף רגיל, הקלטה קצרה מאוד, והמשך ארוך אחרי שתיקה: בלי שינוי
    plain = _pcm(speech)
    assert tts.trim_tail(plain) == plain and tts.trim_tail(b"\x00" * 100) == b"\x00" * 100
    long_end = _pcm(speech, [0] * int(0.3 * 24000), _tone(0.6, 3800, 32767))
    assert tts.trim_tail(long_end) == long_end
