import datetime
import http.server
import json
import os
import re
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
PORT = int(os.environ.get("PORT", "8000"))
SERVER_VERSION = "EvenG2Agent/1.5"
USER_AGENT = SERVER_VERSION
# MET Norway는 연락처가 담긴 User-Agent를 요구한다.
MET_NO_USER_AGENT = f"{SERVER_VERSION} github.com/dnklm1125/dnere13"
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")

KST = datetime.timezone(datetime.timedelta(hours=9))
WEEKDAYS = ["월", "화", "수", "목", "금", "토", "일"]

DEFAULT_LOCATION = "경기도 고양시 덕양구 삼송동"
DEFAULT_LATITUDE = 37.6550
DEFAULT_LONGITUDE = 126.8943
WEATHER_TIMEOUT = 8
WEATHER_CACHE_SECONDS = 600
HEJHOME_TIMEOUT = 6
MAX_CONTEXT_MESSAGES = 12
MAX_HISTORY_MESSAGES = 20
# Groq 무료 플랜은 gpt-oss-120b 기준 분당 8,000 토큰(요청 1건의 상한이기도 하다).
# 프롬프트·대화·max_tokens 예약분이 모두 여기에 들어가므로 넉넉히 잘라 둔다.
CONVERSATION_CHAR_BUDGET = 4500
GROQ_MAX_OUTPUT_TOKENS = 700
GROQ_TIMEOUT = 30
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
RETRYABLE_GROQ_STATUSES = (400, 413, 422, 500, 502, 503)

# 1순위: MET Norway Locationforecast 2.0 (API 키 없음, Render 공용 IP에서도 429가 없다)
MET_NO_URL = (
    "https://api.met.no/weatherapi/locationforecast/2.0/compact"
    f"?lat={DEFAULT_LATITUDE:.4f}&lon={DEFAULT_LONGITUDE:.4f}"
)
MET_NO_TIMEOUT = 6
# 2순위: wttr.in (키 없음, 강수확률 제공)
WTTR_URL = f"https://wttr.in/{DEFAULT_LATITUDE:.4f},{DEFAULT_LONGITUDE:.4f}?format=j1"
WTTR_TIMEOUT = 6
# 3순위: Open-Meteo (Render 공용 IP에서 429가 잦아 마지막에만 시도)
WEATHER_URL = (
    "https://api.open-meteo.com/v1/forecast"
    f"?latitude={DEFAULT_LATITUDE}&longitude={DEFAULT_LONGITUDE}"
    "&current=temperature_2m,weather_code"
    "&hourly=temperature_2m,precipitation_probability,weather_code"
    "&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"
    "&timezone=Asia%2FSeoul&forecast_days=3"
)

AIR_QUALITY_URL = (
    "https://air-quality-api.open-meteo.com/v1/air-quality"
    f"?latitude={DEFAULT_LATITUDE}&longitude={DEFAULT_LONGITUDE}"
    "&current=pm10,pm2_5"
    "&timezone=Asia%2FSeoul"
)

BASE_SYSTEM_PROMPT = (
    "당신은 이븐 리얼리티즈 G2 스마트 안경에 연결된 AI 비서입니다. "
    "안경의 작은 초록색 화면에 텍스트만 표시되므로, 마크다운 기호(*, #, **) 없이 "
    "자연스러운 한국어로 짧고 명확하게 핵심만 1~3문장으로 답하세요."
)

WEATHER_KEYWORDS = [
    "날씨",
    "기온",
    "온도",
    "습도",
    "강수",
    "예보",
    "우산",
    "미세먼지",
    "초미세먼지",
    "황사",
    "흐림",
    "맑",
    "춥",
    "추워",
    "덥",
    "더워",
    "비가",
    "비와",
    "비오",
    "비 온",
    "비올",
    "눈이",
    "눈와",
    "눈오",
    "눈 온",
    "눈올",
    "바람",
    "날 ",
]

WEATHER_CODE_TEXT = {
    0: "맑음",
    1: "대체로 맑음",
    2: "구름 조금",
    3: "흐림",
    45: "안개",
    48: "서리 안개",
    51: "약한 이슬비",
    53: "이슬비",
    55: "강한 이슬비",
    56: "어는 이슬비",
    57: "강한 어는 이슬비",
    61: "약한 비",
    63: "비",
    65: "강한 비",
    66: "어는 비",
    67: "강한 어는 비",
    71: "약한 눈",
    73: "눈",
    75: "강한 눈",
    77: "눈 알갱이",
    80: "약한 소나기",
    81: "소나기",
    82: "강한 소나기",
    85: "약한 소나기 눈",
    86: "강한 소나기 눈",
    95: "천둥번개",
    96: "천둥번개와 우박",
    99: "강한 천둥번개와 우박",
}

RAIN_CODES = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
SNOW_CODES = {71, 73, 75, 77, 85, 86}

AIR_KEYWORDS = ["미세먼지", "초미세먼지", "황사", "공기질", "대기질", "공기 나쁘"]

# 헤이홈(Goqual) Open API v3
try:
    HEJHOME_TIMEOUT = max(3, min(10, float(os.environ.get("HEJHOME_TIMEOUT", HEJHOME_TIMEOUT))))
except ValueError:
    HEJHOME_TIMEOUT = 6
HEJHOME_BASE_URL = (
    os.environ.get("HEJHOME_BASE_URL", "https://openapi.goqual.com/v3").rstrip("/")
)
HEJHOME_API_KEY = (os.environ.get("HEJHOME_API_KEY") or "").strip()
HEJHOME_DEVICE_CACHE_SECONDS = 600
HEJHOME_STATE_CACHE_SECONDS = 60
HEJHOME_MAX_REPEAT = 10

# 기기 이름 별칭. 키는 헤이홈 기기 이름을 공백 제거·소문자로 만든 값과 비교한다.
# 한국어 음성인식(STT)이 흔히 다르게 받아쓰는 형태를 함께 넣는다.
DEVICE_ALIASES = {
    "tv": (
        "tv",
        "티비",
        "티브이",
        "티브",
        "티피",
        "티뷔",
        "텔레비전",
        "텔레비젼",
        "테레비",
        "텔레비",
        "ㅌㅂ",
    ),
    "에어컨": (
        "에어컨",
        "에어콘",
        "에어컨디셔너",
        "에어컨디셔닝",
        "에어콘디셔너",
        "에컨",
        "냉방기",
    ),
    "선풍기": ("선풍기", "선풍", "서큘레이터", "써큘레이터", "팬"),
}

# 기기 이름 없이도 기능만으로 대상 기기를 특정할 수 있는 말들
VOLUME_WORDS = ("볼륨", "음량", "소리", "소음")
CHANNEL_WORDS = ("채널", "방송")
ROTATE_WORDS = ("회전", "좌우", "스윙")
TEMPERATURE_WORDS = ("냉방", "난방", "온도", "풍량", "시원", "따뜻", "제습", "몇도")

CONTROL_VERBS = (
    "켜",
    "꺼",
    "끄",
    "올려",
    "올리",
    "내려",
    "내리",
    "높여",
    "낮춰",
    "줄여",
    "키워",
    "틀어",
    "멈춰",
    "바꿔",
    "설정",
    "맞춰",
    "회전",
    "볼륨",
    "채널",
    "냉방",
    "난방",
    "풍량",
    "세게",
    "약하게",
    "조용",
    "전원",
    "해줘",
    "해 줘",
    "설정해",
    "도로",
)

DEVICE_STATE_KEYWORDS = (
    "상태",
    "켜져",
    "꺼져",
    "몇 도",
    "몇도",
    "설정",
    "목록",
    "뭐 있",
    "뭐있",
    "어때",
)

MODE_LABELS = {"cool": "냉방", "heat": "난방", "auto": "자동"}

KEY_LABELS = {
    "power": "전원",
    "volume_up": "음량 올림",
    "volume down": "음량 내림",
    "channel_up": "채널 올림",
    "channel_down": "채널 내림",
    "navigate_up": "위",
    "navigate_down": "아래",
    "navigate_left": "왼쪽",
    "navigate_right": "오른쪽",
    "ok": "확인",
    "back": "뒤로",
    "menu": "메뉴",
    "homepage": "홈",
    "회전": "회전",
    "모드": "모드",
    "swing_mode": "스윙",
    "timing": "타이머",
    "anion_ac": "음이온",
    "Lte 소리음": "소리음",
}

chat_history = []
history_lock = threading.Lock()
weather_cache = {"fetched_at": 0.0, "summary": None}
air_cache = {"fetched_at": 0.0, "summary": None}
hejhome_device_cache = {"fetched_at": 0.0, "devices": []}
hejhome_state_cache = {"fetched_at": 0.0, "states": {}}


# ---------------------------------------------------------------------------
# 시각 · 위치
# ---------------------------------------------------------------------------


def kst_now():
    return datetime.datetime.now(KST)


def describe_date(dt):
    return f"{dt.year}년 {dt.month}월 {dt.day}일 {WEEKDAYS[dt.weekday()]}요일"


def short_date(dt):
    return f"{dt.month:02d}/{dt.day:02d}({WEEKDAYS[dt.weekday()]})"


# ---------------------------------------------------------------------------
# 날씨 (1순위 MET Norway → 2순위 wttr.in → 3순위 Open-Meteo)
# ---------------------------------------------------------------------------


def needs_weather(text):
    if not text:
        return False
    for kw in WEATHER_KEYWORDS:
        if kw in text:
            return True
    # "비"는 한 글자라서 '비슷', '비용' 같은 말에 걸리지 않게 띄어 쓴 경우만 본다.
    if re.search(r"비(?=\s|$|[?!.,~])", text):
        return True
    return False


def needs_air_quality(text):
    if not text:
        return False
    return any(kw in text for kw in AIR_KEYWORDS)


def pm_grade(value, kind):
    """환경부 기준 대기질 등급 (kind: 'pm10' 또는 'pm2_5')."""
    if kind == "pm10":
        limits = (30, 80, 150)
    else:
        limits = (15, 35, 75)
    if value <= limits[0]:
        return "좋음"
    if value <= limits[1]:
        return "보통"
    if value <= limits[2]:
        return "나쁨"
    return "매우나쁨"


def format_air_quality(data, now=None):
    now = now or kst_now()
    current = data.get("current") or {}
    lines = [
        f"기준 위치: {DEFAULT_LOCATION}",
        f"조회 시각: {now.strftime('%Y-%m-%d %H:%M')} KST",
    ]
    pm10 = current.get("pm10")
    pm25 = current.get("pm2_5")
    if pm10 is not None:
        pm10 = float(pm10)
        lines.append(f"미세먼지(PM10): {pm10:.0f} 마이크로그램/세제곱미터, {pm_grade(pm10, 'pm10')}")
    if pm25 is not None:
        pm25 = float(pm25)
        lines.append(f"초미세먼지(PM2.5): {pm25:.0f} 마이크로그램/세제곱미터, {pm_grade(pm25, 'pm2_5')}")
    if pm10 is None and pm25 is None:
        return None
    return "\n".join(lines)


def describe_code(code):
    try:
        code = int(code)
    except (TypeError, ValueError):
        return "알 수 없음"
    return WEATHER_CODE_TEXT.get(code, "알 수 없음")


def _hour_label(hour):
    return f"{hour:02d}시"


def summarize_rain_hours(hourly, date_str, threshold=60):
    """해당 날짜의 시간대별 강수(비/눈) 구간을 '15시~18시 비 (최대 80%)' 형태로 요약한다."""
    times = hourly.get("time") or []
    probs = hourly.get("precipitation_probability") or []
    codes = hourly.get("weather_code") or []

    marks = []
    for i, t in enumerate(times):
        if not isinstance(t, str) or not t.startswith(date_str):
            continue
        try:
            hour = int(t[11:13])
        except ValueError:
            continue
        code = codes[i] if i < len(codes) else None
        prob = probs[i] if i < len(probs) else None
        try:
            code_int = int(code)
        except (TypeError, ValueError):
            code_int = None
        prob_int = None
        try:
            prob_int = int(prob)
        except (TypeError, ValueError):
            prob_int = None

        is_snow = code_int in SNOW_CODES
        is_rain = code_int in RAIN_CODES
        if is_snow or is_rain or (prob_int is not None and prob_int >= threshold):
            marks.append((hour, is_snow, is_rain, prob_int or 0))

    if not marks:
        return ""

    groups = []
    current = [marks[0]]
    for item in marks[1:]:
        if item[0] == current[-1][0] + 1:
            current.append(item)
        else:
            groups.append(current)
            current = [item]
    groups.append(current)

    parts = []
    for group in groups:
        start_hour = group[0][0]
        end_hour = group[-1][0] + 1
        if any(g[1] for g in group):
            label = "눈"
        elif any(g[2] for g in group):
            label = "비"
        else:
            label = "비나 눈 가능성"
        max_prob = max(g[3] for g in group)
        parts.append(f"{_hour_label(start_hour)}~{_hour_label(end_hour)} {label} (최대 {max_prob}%)")
    return ", ".join(parts)


def format_weather(data, now=None):
    now = now or kst_now()
    current = data.get("current") or {}
    daily = data.get("daily") or {}
    hourly = data.get("hourly") or {}

    lines = [
        f"기준 위치: {DEFAULT_LOCATION} (위도 {DEFAULT_LATITUDE:.4f}, 경도 {DEFAULT_LONGITUDE:.4f})",
        f"조회 시각: {now.strftime('%Y-%m-%d %H:%M')} KST",
    ]

    cur_temp = current.get("temperature_2m")
    if cur_temp is not None:
        lines.append(f"현재: {round(float(cur_temp), 1)}도, {describe_code(current.get('weather_code'))}")

    dates = daily.get("time") or []
    codes = daily.get("weather_code") or []
    tmax = daily.get("temperature_2m_max") or []
    tmin = daily.get("temperature_2m_min") or []
    pmax = daily.get("precipitation_probability_max") or []
    labels = ["오늘", "내일", "모레"]

    for i, date_str in enumerate(dates[:3]):
        try:
            d = datetime.date.fromisoformat(date_str)
            day_label = f"{labels[i]}({d.month:02d}/{d.day:02d} {WEEKDAYS[d.weekday()]})"
        except (TypeError, ValueError):
            day_label = f"{labels[i]}({date_str})"

        pieces = [day_label, describe_code(codes[i] if i < len(codes) else None)]

        if i < len(tmin) and tmin[i] is not None and i < len(tmax) and tmax[i] is not None:
            pieces.append(f"최저 {round(float(tmin[i]), 1)}도/최고 {round(float(tmax[i]), 1)}도")
        if i < len(pmax) and pmax[i] is not None:
            pieces.append(f"강수확률 {int(pmax[i])}%")

        rain_info = summarize_rain_hours(hourly, date_str)
        if rain_info:
            pieces.append(rain_info)
        else:
            pieces.append("비/눈 소식 없음")

        lines.append(", ".join(pieces))

    return "\n".join(lines)


def _fetch_json(url, timeout=None, attempts=1, user_agent=None):
    """JSON GET 호출. attempts 만큼 시도하고 (데이터, 오류문자열)을 돌려준다."""
    last_error = None
    for attempt in range(max(1, attempts)):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": user_agent or USER_AGENT}, method="GET"
            )
            with urllib.request.urlopen(req, timeout=timeout or WEATHER_TIMEOUT) as resp:
                return json.loads(resp.read().decode("utf-8")), None
        except Exception as e:  # 타임아웃 · 네트워크 · JSON 오류 모두 여기서 흡수
            last_error = f"{type(e).__name__}: {e}"[:200]
            if attempt + 1 < max(1, attempts):
                time.sleep(0.5)
    return None, last_error


def _fetch_open_meteo(url, timeout=None, attempts=2):
    """Open-Meteo GET 호출. 기본은 한 번 실패하면 한 번 더 시도한다."""
    return _fetch_json(url, timeout=timeout, attempts=attempts)


# ---------------------------------------------------------------------------
# MET Norway (met.no) Locationforecast 2.0
# ---------------------------------------------------------------------------


def _parse_iso_kst(text):
    """'2026-12-11T13:00:00Z' 같은 시각을 KST datetime으로 바꾼다."""
    try:
        aware = datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if aware.tzinfo is None:
        aware = aware.replace(tzinfo=datetime.timezone.utc)
    return aware.astimezone(KST)


def describe_symbol(symbol_code):
    """met.no symbol_code('lightrain', 'partlycloudy_night' 등)를 한국어로 바꾼다."""
    code = str(symbol_code or "").strip().lower()
    if not code:
        return "알 수 없음"
    base = code.split("_")[0]
    simple = {
        "clearsky": "맑음",
        "fair": "대체로 맑음",
        "partlycloudy": "구름 조금",
        "cloudy": "흐림",
        "fog": "안개",
    }
    if base in simple:
        return simple[base]

    kind = precip_kind(base)
    if not kind:
        return "알 수 없음"
    if "showers" in base:
        kind = {"비": "소나기", "눈": "소나기 눈", "진눈깨비": "진눈깨비 소나기"}[kind]
    intensity = ""
    if base.startswith("light"):
        intensity = "약한 "
    elif base.startswith("heavy"):
        intensity = "강한 "
    text = intensity + kind
    if "thunder" in base:
        text += "와 천둥번개"
    return text


def precip_kind(symbol_code):
    """강수 종류만 뽑는다: '비' / '눈' / '진눈깨비' / ''(없음)."""
    base = str(symbol_code or "").strip().lower().split("_")[0]
    if "sleet" in base:
        return "진눈깨비"
    if "snow" in base:
        return "눈"
    if "rain" in base:
        return "비"
    return ""


def _to_float(value):
    try:
        return round(float(value), 1)
    except (TypeError, ValueError):
        return None


def parse_met_no_timeseries(data):
    """met.no compact 응답의 timeseries를 KST 기준 항목 목록으로 평탄화한다.

    항목: {time(KST datetime), temp(℃), symbol, precip(mm), step(1|6|0)}
    step은 그 항목의 강수·기호가 덮는 시간 폭(1시간/6시간)이다.
    """
    properties = (data or {}).get("properties") or {}
    series = properties.get("timeseries") or []
    entries = []
    for item in series:
        if not isinstance(item, dict):
            continue
        when = _parse_iso_kst(item.get("time"))
        if when is None:
            continue
        block = item.get("data") or {}
        instant = (block.get("instant") or {}).get("details") or {}
        next_1 = block.get("next_1_hours") or {}
        next_6 = block.get("next_6_hours") or {}
        chosen = next_1 or next_6 or {}
        step = 1 if next_1 else (6 if next_6 else 0)
        entries.append(
            {
                "time": when,
                "temp": _to_float(instant.get("air_temperature")),
                "symbol": (chosen.get("summary") or {}).get("symbol_code"),
                "precip": _to_float((chosen.get("details") or {}).get("precipitation_amount")),
                "step": step,
            }
        )
    return entries


def summarize_met_no_rain(day_entries):
    """met.no 시간대별 항목에서 '15시~18시 비 (누적 0.6mm)' 구간을 만든다."""
    marks = []
    for entry in day_entries:
        if entry.get("step") != 1:
            continue  # 6시간 묶음은 시간 구간 계산이 어긋나 제외
        kind = precip_kind(entry.get("symbol"))
        amount = entry.get("precip") or 0.0
        if kind or amount >= 0.1:
            marks.append((entry["time"].hour, kind, amount))

    if not marks:
        return ""

    groups = []
    current = [marks[0]]
    for item in marks[1:]:
        if item[0] == current[-1][0] + 1:
            current.append(item)
        else:
            groups.append(current)
            current = [item]
    groups.append(current)

    parts = []
    for group in groups:
        start_hour = group[0][0]
        end_hour = group[-1][0] + 1
        kinds = {g[1] for g in group}
        if "눈" in kinds:
            label = "눈"
        elif "진눈깨비" in kinds:
            label = "진눈깨비"
        elif "비" in kinds:
            label = "비"
        else:
            label = "비나 눈 가능성"
        total = sum(g[2] for g in group)
        suffix = f" (누적 {total:.1f}mm)" if total >= 0.1 else ""
        parts.append(f"{_hour_label(start_hour)}~{_hour_label(end_hour)} {label}{suffix}")
    return ", ".join(parts)


def _met_no_day_symbol(day_entries):
    """그 날짜의 대표 날씨 기호: 정오에 가장 가까운 항목의 symbol_code."""
    candidates = [e for e in day_entries if e.get("symbol")]
    if not candidates:
        return None

    def distance(entry):
        when = entry["time"]
        return abs((when.hour * 60 + when.minute) - 12 * 60)

    return min(candidates, key=distance)["symbol"]


def format_met_no_weather(data, now=None):
    """met.no 예보를 기존 get_weather_context() 포맷과 같은 모양의 문자열로 만든다."""
    now = now or kst_now()
    entries = parse_met_no_timeseries(data)
    if not entries:
        return None

    lines = [
        "출처: MET Norway(api.met.no) 예보",
        f"기준 위치: {DEFAULT_LOCATION} (위도 {DEFAULT_LATITUDE:.4f}, 경도 {DEFAULT_LONGITUDE:.4f})",
        f"조회 시각: {now.strftime('%Y-%m-%d %H:%M')} KST",
    ]

    current = entries[0]
    if current.get("temp") is not None:
        lines.append(f"현재: {current['temp']:.1f}도, {describe_symbol(current.get('symbol'))}")

    dates = []
    for entry in entries:
        day = entry["time"].date()
        if day not in dates:
            dates.append(day)

    labels = ["오늘", "내일", "모레"]
    for i, day in enumerate(dates[:3]):
        day_entries = [e for e in entries if e["time"].date() == day]
        day_label = f"{labels[i]}({day.month:02d}/{day.day:02d} {WEEKDAYS[day.weekday()]})"
        pieces = [day_label, describe_symbol(_met_no_day_symbol(day_entries))]

        temps = [e["temp"] for e in day_entries if e.get("temp") is not None]
        if temps:
            # 오늘은 이미 지난 시간이 시계열에 없으므로 '남은 시간 기준'임을 밝힌다.
            prefix = "남은 시간 기준 " if i == 0 else ""
            pieces.append(f"{prefix}최저 {min(temps):.1f}도/최고 {max(temps):.1f}도")

        rain_info = summarize_met_no_rain(day_entries)
        if rain_info:
            pieces.append(rain_info)
        else:
            total = sum((e.get("precip") or 0.0) for e in day_entries)
            pieces.append(f"강수 예보 누적 {total:.1f}mm" if total >= 0.1 else "비/눈 소식 없음")
        lines.append(", ".join(pieces))

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# wttr.in (2순위 폴백)
# ---------------------------------------------------------------------------


def describe_wttr_text(text):
    """wttr.in의 영어 날씨 설명을 한국어로 바꾼다."""
    lowered = str(text or "").strip().lower()
    if not lowered:
        return "알 수 없음"
    if "thunder" in lowered:
        return "천둥번개"
    if "snow" in lowered or "blizzard" in lowered:
        return "눈"
    if "sleet" in lowered or "freezing" in lowered or "ice" in lowered:
        return "진눈깨비"
    if "heavy rain" in lowered or "torrential" in lowered:
        return "강한 비"
    if "drizzle" in lowered or "light rain" in lowered or "patchy rain" in lowered:
        return "약한 비"
    if "rain" in lowered or "shower" in lowered:
        return "비"
    if "mist" in lowered or "fog" in lowered:
        return "안개"
    if "overcast" in lowered:
        return "흐림"
    if "partly" in lowered or "cloudy" in lowered:
        return "구름 조금"
    if "clear" in lowered or "sunny" in lowered:
        return "맑음"
    return "알 수 없음"


def _wttr_hour(time_text):
    """wttr.in의 '0'·'300'·'1500' 같은 시각 표기를 0~23시로 바꾼다."""
    text = str(time_text or "").strip()
    if not text.isdigit():
        return None
    value = int(text)
    if value < 100:
        return value
    hour = value // 100
    return hour if 0 <= hour <= 23 else None


def _wttr_text_of(item):
    desc = item.get("weatherDesc")
    if isinstance(desc, list):
        desc = desc[0] if desc else None
    if isinstance(desc, dict):
        return desc.get("value")
    return desc


def summarize_wttr_rain_hours(hourly, threshold=60):
    """wttr.in 시간대별 강수확률이 높은 구간을 '15시~18시 비 (최대 70%)'로 묶는다."""
    marks = []
    for item in hourly or []:
        if not isinstance(item, dict):
            continue
        hour = _wttr_hour(item.get("time"))
        if hour is None:
            continue
        try:
            chance = int(item.get("chanceofrain") or 0)
        except (TypeError, ValueError):
            chance = 0
        if chance < threshold:
            continue
        kind = precip_kind(describe_wttr_text(_wttr_text_of(item)))
        marks.append((hour, kind, chance))

    if not marks:
        return ""

    groups = []
    current = [marks[0]]
    for item in marks[1:]:
        if item[0] == current[-1][0] + 3:  # wttr.in은 3시간 간격
            current.append(item)
        else:
            groups.append(current)
            current = [item]
    groups.append(current)

    parts = []
    for group in groups:
        start_hour = group[0][0]
        end_hour = group[-1][0] + 3
        label = "눈" if any(g[1] == "눈" for g in group) else "비"
        parts.append(f"{_hour_label(start_hour)}~{_hour_label(end_hour)} {label} (최대 {max(g[2] for g in group)}%)")
    return ", ".join(parts)


def format_wttr_weather(data, now=None):
    """wttr.in j1 응답을 met.no와 같은 모양의 요약 문자열로 만든다."""
    now = now or kst_now()
    current_block = (data or {}).get("current_condition") or []
    days = (data or {}).get("weather") or []
    if not current_block and not days:
        return None

    lines = [
        "출처: wttr.in 예보",
        f"기준 위치: {DEFAULT_LOCATION} (위도 {DEFAULT_LATITUDE:.4f}, 경도 {DEFAULT_LONGITUDE:.4f})",
        f"조회 시각: {now.strftime('%Y-%m-%d %H:%M')} KST",
    ]

    if current_block and isinstance(current_block[0], dict):
        current = current_block[0]
        temp = _to_float(current.get("temp_C"))
        if temp is not None:
            lines.append(f"현재: {temp:.1f}도, {describe_wttr_text(_wttr_text_of(current))}")

    labels = ["오늘", "내일", "모레"]
    for i, day in enumerate(days[:3]):
        if not isinstance(day, dict):
            continue
        try:
            parsed = datetime.date.fromisoformat(str(day.get("date")))
            day_label = f"{labels[i]}({parsed.month:02d}/{parsed.day:02d} {WEEKDAYS[parsed.weekday()]})"
        except (TypeError, ValueError):
            day_label = f"{labels[i]}({day.get('date')})"

        hourly = [h for h in (day.get("hourly") or []) if isinstance(h, dict)]
        noon = [h for h in hourly if _wttr_hour(h.get("time")) == 12] or hourly
        pieces = [day_label, describe_wttr_text(_wttr_text_of(noon[0]) if noon else None)]

        low = _to_float(day.get("mintempC"))
        high = _to_float(day.get("maxtempC"))
        if low is not None and high is not None:
            pieces.append(f"최저 {low:.1f}도/최고 {high:.1f}도")

        chances = []
        for item in hourly:
            try:
                chances.append(int(item.get("chanceofrain") or 0))
            except (TypeError, ValueError):
                continue
        if chances:
            pieces.append(f"강수확률 최대 {max(chances)}%")

        rain_info = summarize_wttr_rain_hours(hourly)
        if rain_info:
            pieces.append(rain_info)
        lines.append(", ".join(pieces))

    return "\n".join(lines)


def _weather_from_met_no():
    data, error = _fetch_json(
        MET_NO_URL, timeout=MET_NO_TIMEOUT, attempts=1, user_agent=MET_NO_USER_AGENT
    )
    if error is not None:
        print(f"[met.no 날씨 오류] {error}")
        _record_llm_error("met-no-weather", None, code="met_no_fetch_failed", message=error)
        return None
    try:
        return format_met_no_weather(data)
    except Exception as e:
        print(f"[met.no 날씨 파싱 오류] {type(e).__name__}: {e}")
        _record_llm_error("met-no-weather", None, code="met_no_parse_failed", message=str(e)[:200])
        return None


def _weather_from_wttr():
    data, error = _fetch_json(WTTR_URL, timeout=WTTR_TIMEOUT, attempts=1)
    if error is not None:
        print(f"[wttr.in 날씨 오류] {error}")
        _record_llm_error("wttr-weather", None, code="wttr_fetch_failed", message=error)
        return None
    try:
        return format_wttr_weather(data)
    except Exception as e:
        print(f"[wttr.in 날씨 파싱 오류] {type(e).__name__}: {e}")
        _record_llm_error("wttr-weather", None, code="wttr_parse_failed", message=str(e)[:200])
        return None


def _weather_from_open_meteo():
    data, error = _fetch_open_meteo(WEATHER_URL, timeout=WEATHER_TIMEOUT, attempts=1)
    if error is not None:
        print(f"[Open-Meteo 날씨 오류] {error}")
        _record_llm_error("open-meteo-weather", None, code="weather_fetch_failed", message=error)
        return None
    try:
        return format_weather(data)
    except Exception as e:
        print(f"[Open-Meteo 날씨 파싱 오류] {type(e).__name__}: {e}")
        _record_llm_error("open-meteo-weather", None, code="weather_parse_failed", message=str(e)[:200])
        return None


def fetch_weather_summary(force=False):
    """삼송동 날씨를 met.no → wttr.in → Open-Meteo 순으로 받아 요약한다. 모두 실패하면 None."""
    now_ts = time.time()
    cached = weather_cache.get("summary")
    if not force and cached and now_ts - weather_cache.get("fetched_at", 0) < WEATHER_CACHE_SECONDS:
        return cached

    failures = []
    for source, fetcher in (
        ("met.no", _weather_from_met_no),
        ("wttr.in", _weather_from_wttr),
        ("open-meteo", _weather_from_open_meteo),
    ):
        summary = fetcher()
        if summary:
            weather_cache["summary"] = summary
            weather_cache["fetched_at"] = now_ts
            weather_cache["source"] = source
            if source != "met.no":
                print(f"[날씨] {source} 폴백 사용")
            return summary
        failures.append(source)

    print(f"[날씨] 모든 예보 소스 실패: {', '.join(failures)}")
    _record_llm_error(
        "weather-forecast",
        None,
        code="weather_fetch_failed",
        message=f"all sources failed: {', '.join(failures)}",
    )
    return None


def fetch_air_quality_summary(force=False):
    """Open-Meteo 대기질 API로 삼송동 미세먼지를 받아 요약한다. 실패하면 None."""
    now_ts = time.time()
    cached = air_cache.get("summary")
    if not force and cached and now_ts - air_cache.get("fetched_at", 0) < WEATHER_CACHE_SECONDS:
        return cached

    data, error = _fetch_open_meteo(AIR_QUALITY_URL)
    if error is not None:
        print(f"[대기질 API 오류] {error}")
        _record_llm_error("open-meteo-air", None, code="air_fetch_failed", message=error)
        return None

    try:
        summary = format_air_quality(data)
    except Exception as e:
        print(f"[대기질 파싱 오류] {type(e).__name__}: {e}")
        _record_llm_error("open-meteo-air", None, code="air_parse_failed", message=str(e)[:200])
        return None

    if not summary:
        return None
    air_cache["summary"] = summary
    air_cache["fetched_at"] = now_ts
    return summary


# ---------------------------------------------------------------------------
# 헤이홈 Open API v3 (스마트홈 기기 조회 · 제어)
# ---------------------------------------------------------------------------


class HejHomeError(Exception):
    """헤이홈 API 호출 실패. status 가 None 이면 네트워크·타임아웃 오류다."""

    def __init__(self, message, status=None, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


def hejhome_enabled():
    return bool(HEJHOME_API_KEY)


def _safe_json(raw):
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        return None


def hejhome_request(method, path, payload=None, timeout=None):
    """헤이홈 Open API 호출. 실패하면 HejHomeError를 던진다."""
    if not HEJHOME_API_KEY:
        raise HejHomeError("HEJHOME_API_KEY 없음")
    url = f"{HEJHOME_BASE_URL}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "X-API-Key": HEJHOME_API_KEY,
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout or HEJHOME_TIMEOUT) as resp:
            return resp.status, _safe_json(resp.read())
    except urllib.error.HTTPError as e:
        body = _safe_json(e.read())
        code = (body or {}).get("code") if isinstance(body, dict) else None
        raise HejHomeError(f"{method} {path} -> HTTP {e.code}", status=e.code, code=code)
    except Exception as e:
        raise HejHomeError(f"{method} {path} -> {e}")


def normalize_device_name(name):
    return re.sub(r"\s+", "", (name or "")).lower()


def fetch_device_capabilities(device_id):
    try:
        _, body = hejhome_request("GET", f"/devices/{urllib.parse.quote(device_id, safe='')}/capabilities")
    except HejHomeError as e:
        print(f"[헤이홈 능력 조회 오류] {e}")
        return []
    caps = (body or {}).get("capabilities") or []
    return [c for c in caps if isinstance(c, dict)]


def fetch_devices(force=False):
    """연결 계정의 기기 목록(+능력)을 돌려준다. 실패하면 직전 캐시를 쓴다."""
    now_ts = time.time()
    cached = hejhome_device_cache.get("devices") or []
    if (
        not force
        and cached
        and now_ts - hejhome_device_cache.get("fetched_at", 0) < HEJHOME_DEVICE_CACHE_SECONDS
    ):
        return cached

    try:
        _, body = hejhome_request("GET", "/devices")
    except HejHomeError as e:
        print(f"[헤이홈 기기 조회 오류] {e}")
        return cached

    previous = {dev.get("id"): dev for dev in cached}
    devices = []
    for item in (body or {}).get("items") or []:
        if not isinstance(item, dict):
            continue
        name = (item.get("name") or "").strip()
        if not name or "허브" in name:
            continue  # IR 허브 자체는 제어할 것이 없다
        caps = fetch_device_capabilities(item.get("id"))
        if not caps and previous.get(item.get("id")):
            caps = previous[item["id"]].get("capabilities") or []
        devices.append(
            {
                "id": item.get("id"),
                "name": name,
                "connection": item.get("connection") or "",
                "capabilities": caps,
            }
        )

    hejhome_device_cache["devices"] = devices
    hejhome_device_cache["fetched_at"] = now_ts
    return devices


def parse_reported(reported):
    """상태 조회의 reported 배열을 {능력: 값} 사전으로 평탄화한다."""
    state = {}
    for entry in reported or []:
        if not isinstance(entry, dict):
            continue
        for key, value in entry.items():
            if key in (
                "reportedAt",
                "receivedAt",
                "fieldReportedAt",
                "instance",
                "readStatus",
            ):
                continue
            state[key] = value
    return state


def fetch_device_states(force=False):
    """모든 기기의 마지막 보고 상태를 {deviceId: state}로 돌려준다."""
    now_ts = time.time()
    cached = hejhome_state_cache.get("states") or {}
    if (
        not force
        and cached
        and now_ts - hejhome_state_cache.get("fetched_at", 0) < HEJHOME_STATE_CACHE_SECONDS
    ):
        return cached

    try:
        _, body = hejhome_request("GET", "/devices/states")
    except HejHomeError as e:
        print(f"[헤이홈 상태 조회 오류] {e}")
        return cached

    states = {}
    for item in (body or {}).get("items") or []:
        if isinstance(item, dict) and item.get("deviceId"):
            states[item["deviceId"]] = parse_reported(item.get("reported"))
    hejhome_state_cache["states"] = states
    hejhome_state_cache["fetched_at"] = now_ts
    return states


def find_device(devices, query):
    """기기 이름(또는 별칭)으로 기기를 찾는다. 공백 제거·소문자 비교."""
    q = normalize_device_name(query)
    if not q:
        return None
    normalized = [(dev, normalize_device_name(dev.get("name"))) for dev in devices]
    for dev, name in normalized:
        if name == q:
            return dev
    for dev, name in normalized:
        if q in name:
            return dev
    for canonical, aliases in DEVICE_ALIASES.items():
        if q == canonical or q in aliases:
            for dev, name in normalized:
                if canonical in name:
                    return dev
    return None


def find_device_in_text(text, devices):
    """문장 안에 언급된 기기를 찾는다 (기기 이름 → 별칭 순)."""
    norm = normalize_device_name(text)
    if not norm:
        return None
    normalized = [(dev, normalize_device_name(dev.get("name"))) for dev in devices]
    for dev, name in normalized:
        if name and name in norm:
            return dev
    for canonical, aliases in DEVICE_ALIASES.items():
        if any(alias in norm for alias in aliases):
            for dev, name in normalized:
                if canonical in name:
                    return dev
    return None


def device_action_text(device):
    """기기 능력을 시스템 프롬프트에 넣을 한 줄 설명으로 만든다."""
    types = {c.get("type"): c for c in device.get("capabilities") or [] if c.get("type")}
    parts = []
    if "onOff" in types:
        parts.append("전원 켜기/끄기")
    mode = types.get("mode") or {}
    if mode:
        values = "/".join(mode.get("values") or [])
        parts.append(f"모드 {values}" if values else "모드")
    temp = (types.get("targetTemperature") or {}).get("range") or {}
    if temp:
        try:
            parts.append(f"목표온도 {int(temp['min'])}~{int(temp['max'])}도")
        except (KeyError, TypeError, ValueError):
            parts.append("목표온도")
    fan = types.get("fanSpeed") or {}
    if fan:
        values = "/".join(fan.get("values") or [])
        parts.append(f"풍량 {values}" if values else "풍량")
    ir = types.get("irKey") or {}
    if ir:
        values = [v for v in (ir.get("values") or []) if v]
        parts.append("IR 키: " + ", ".join(values))
    return ", ".join(parts)


def build_state_summary(devices, states):
    lines = []
    for dev in devices:
        state = states.get(dev.get("id")) or {}
        parts = []
        online = (state.get("onlineStatus") or {}).get("online")
        if online is False:
            parts.append("오프라인")
        if isinstance(state.get("onOff"), dict):
            parts.append("전원 " + ("켜짐" if state["onOff"].get("on") else "꺼짐"))
        if isinstance(state.get("mode"), dict) and state["mode"].get("current"):
            current = state["mode"]["current"]
            parts.append(MODE_LABELS.get(current, str(current)))
        if isinstance(state.get("targetTemperature"), dict):
            celsius = state["targetTemperature"].get("celsius")
            if celsius is not None:
                parts.append(f"목표 {float(celsius):g}도")
        if isinstance(state.get("fanSpeed"), dict) and state["fanSpeed"].get("level"):
            parts.append(f"풍량 {state['fanSpeed']['level']}")
        if parts:
            lines.append(f"- {dev.get('name')}: " + ", ".join(parts))
        else:
            lines.append(f"- {dev.get('name')}: 상태 값을 보고하지 않음(IR 기기는 상태 확인 불가)")
    return "\n".join(lines)


def build_device_block(devices, states=None, tool_mode=True):
    """시스템 프롬프트에 넣을 기기 목록 블록.

    tool_mode=True : control_device 도구를 쓸 수 있는 호출(도구 호출용 프롬프트)
    tool_mode=False: 도구가 없는 일반 LLM 호출용. 내부 도구 지시문을 넣지 않는다.
    """
    header = (
        "[헤이홈 스마트홈 기기 - control_device 도구로 제어]"
        if tool_mode
        else "[헤이홈 스마트홈 기기 목록 - 참고용]"
    )
    lines = ["", header]
    for dev in devices:
        actions = device_action_text(dev)
        connection = " (IR 리모컨)" if dev.get("connection") == "IR" else ""
        lines.append(f"- {dev.get('name')}{connection}: {actions or '제어 가능한 동작 없음'}")
    if tool_mode:
        lines.append(
            "기기 제어 요청이면 반드시 control_device 도구를 호출하세요. 도구를 부르지 않고 켰다·껐다고 말하지 마세요."
        )
    else:
        lines.append(
            "아래 목록은 질문에 답할 때 참고만 하세요. 지금은 기기를 직접 제어하는 도구가 없으니, "
            "켰다·껐다거나 신호를 보냈다고 절대 말하지 마세요."
        )
        lines.append(
            "기기를 켜거나 끄라는 요청인데 어느 기기인지 분명하지 않으면, 기기 이름을 짧게 되물으세요."
        )
    if tool_mode:
        lines.append(
            "IR 기기(TV·선풍기·에어컨)는 켜짐/꺼짐을 확인할 수 없으니 '켰다/껐다'라고 단정하지 말고 신호를 보냈다고만 답하세요."
        )
    else:
        lines.append(
            "IR 기기(TV·선풍기·에어컨)는 켜짐/꺼짐을 확인할 수 없는 기기라는 점만 참고하세요."
        )
    lines.append(
        "기기로 무엇을 할 수 있는지(TV 뭐 있어? 같은 질문) 물으면 위 목록의 동작을 기기 이름과 함께 짧게 알려주세요."
    )
    lines.append(
        "IR 키 이름(power, volume_up, channel_down 등)은 그대로 읽지 말고 전원·음량·채널 같은 쉬운 말로 바꿔 1~2문장으로 답하세요."
    )
    if states:
        lines.append("[지금 기기 상태 - 헤이홈 보고값]")
        lines.append(build_state_summary(devices, states))
        lines.append("에어컨 상태는 허브가 마지막으로 보낸 설정값이라 실제와 조금 다를 수 있습니다.")
    return "\n".join(lines)


def is_device_state_question(text):
    """'에어컨 켜져 있어?', '몇 도야?' 같은 상태 질문인지 본다 (제어가 아니다)."""
    stripped = (text or "").strip()
    if not stripped.endswith("?"):
        return False
    if not re.search(r"(켜져|꺼져|상태|몇\s*도|뭐\s*있|어때|알려)", stripped):
        return False
    if re.search(r"(줘|해줘|해|바꿔|올려|내려|틀어|설정|맞춰)", stripped):
        return False
    return True


def has_control_word(text):
    return any(verb in text for verb in CONTROL_VERBS)


def find_device_by_capability(text, devices):
    """기기 이름이 없어도 기능(볼륨·채널·회전·온도)만으로 기기를 특정한다.

    후보가 정확히 한 대일 때만 그 기기를 돌려주고, 여러 대면 None(모호함)을 돌려준다.
    """
    norm = normalize_device_name(text)
    if not norm or not devices:
        return None

    wanted_keys = set()
    wanted_caps = set()
    if any(word in norm for word in VOLUME_WORDS):
        wanted_keys |= {"volume_up", "volume down"}
    if any(word in norm for word in CHANNEL_WORDS):
        wanted_keys |= {"channel_up", "channel_down"}
    if any(word in norm for word in ROTATE_WORDS):
        wanted_keys |= {"회전", "swing_mode"}
    if re.search(r"\d+\s*도", norm) or any(word in norm for word in TEMPERATURE_WORDS):
        wanted_caps |= {"mode", "targetTemperature", "fanSpeed"}
    if not wanted_keys and not wanted_caps:
        return None

    candidates = []
    for dev in devices:
        types = {c.get("type"): c for c in dev.get("capabilities") or [] if c.get("type")}
        dev_keys = set((types.get("irKey") or {}).get("values") or [])
        if (wanted_keys & dev_keys) or (wanted_caps & set(types)):
            candidates.append(dev)
    if len(candidates) == 1:
        return candidates[0]
    return None


def devices_mentioned_in_text(text, devices):
    """문장에 언급된 기기들을 모두 돌려준다 (기기 이름·별칭)."""
    found = []
    norm = normalize_device_name(text)
    if not norm:
        return found
    for dev in devices:
        name = normalize_device_name(dev.get("name"))
        if name and name in norm:
            found.append(dev)
            continue
        for canonical, aliases in DEVICE_ALIASES.items():
            if canonical in name and any(alias in norm for alias in aliases):
                found.append(dev)
                break
    return found


def find_device_in_conversation(conversation, devices, window=4):
    """직전 사용자 말에서 언급된 기기를 찾는다 (한 메시지에 한 대만 나온 경우)."""
    user_messages = [
        msg
        for msg in (conversation or [])
        if isinstance(msg, dict) and msg.get("role") == "user"
    ]
    for msg in reversed(user_messages[-window:]):
        found = devices_mentioned_in_text(msg.get("content") or "", devices)
        if len(found) == 1:
            return found[0]
    return None


def detect_control_intent(text, devices, conversation=None):
    """제어 요청인지 판단하고 대상 기기를 정한다.

    kind: "control"(기기 확정) / "ambiguous"(제어인데 기기를 모름) / "none"
    """
    if not text or not devices:
        return {"kind": "none"}
    if is_device_state_question(text):
        return {"kind": "none"}

    device = find_device_in_text(text, devices)
    if device:
        if has_control_word(text):
            return {"kind": "control", "device": device, "source": "name"}
        return {"kind": "none"}

    if not has_control_word(text):
        return {"kind": "none"}

    device = find_device_by_capability(text, devices)
    if device:
        return {"kind": "control", "device": device, "source": "capability"}

    device = find_device_in_conversation(conversation, devices)
    if device:
        return {"kind": "control", "device": device, "source": "context"}

    return {"kind": "ambiguous"}


def looks_like_control(text, devices, conversation=None):
    """기기 제어 요청인지 판단한다 (LLM 도구 호출을 시도할지 결정)."""
    return detect_control_intent(text, devices, conversation)["kind"] == "control"


def clarify_reply(text, devices):
    """어느 기기인지 모를 때 짧게 되묻는 문장."""
    names = [dev.get("name") for dev in devices if dev.get("name")]
    if not names:
        return "어떤 기기를 제어할까? 기기 이름을 말해 줘."
    listed = ", ".join(names)
    if re.search(r"(꺼|끄|off|종료|멈춰)", text or ""):
        action = "끌까"
    elif re.search(r"(켜|틀어|on|시작)", text or ""):
        action = "켤까"
    else:
        action = "제어할까"
    return f"어떤 기기를 {action}? {listed} 중에서 말해 줘."


def needs_device_state(text):
    if not text:
        return False
    return any(kw in text for kw in DEVICE_STATE_KEYWORDS)


def parse_device_command(text, devices, device=None):
    """LLM 도구 호출이 안 될 때 쓰는 규칙 기반 명령 해석. 실패하면 None."""
    dev = device or find_device_in_text(text, devices)
    if not dev:
        return None
    name = dev.get("name")
    types = {c.get("type") for c in dev.get("capabilities") or []}
    t = text

    repeat = 1
    for pattern in (
        r"(\d+)\s*(?:번|회|칸|단계)",
        r"볼륨\s*(\d+)",
        r"(\d+)\s*(?:올려|내려|올리|내리|높여|낮춰)",
    ):
        m = re.search(pattern, t)
        if m:
            try:
                repeat = max(1, min(HEJHOME_MAX_REPEAT, int(m.group(1))))
            except ValueError:
                repeat = 1
            break

    if "irKey" in types and "onOff" not in types:
        key = None
        if "볼륨" in t or "소리" in t:
            if re.search(r"(올려|올리|키워|높여|크게)", t):
                key = "volume_up"
            elif re.search(r"(내려|내리|줄여|낮춰|작게)", t):
                key = "volume down"
        elif "채널" in t:
            channel = re.search(r"채널\s*(\d+)", t) or re.search(r"(\d+)\s*번\s*채널", t)
            if channel:
                key = str(int(channel.group(1)))
            elif re.search(r"(올려|올리|다음|높여)", t):
                key = "channel_up"
            elif re.search(r"(내려|내리|이전|낮춰)", t):
                key = "channel_down"
        elif "회전" in t:
            key = "회전"
        elif "모드" in t:
            key = "모드"
        elif re.search(r"(꺼|끄|켜|전원)", t):
            key = "power"
        if key:
            if key.isdigit():
                repeat = 1
            return {"device": name, "action": "key", "key": key, "repeat": repeat}
        return None

    # 에어컨처럼 능력(onOff·mode·targetTemperature·fanSpeed)으로 제어하는 기기
    if re.search(r"(꺼|끄|off)", t):
        return {"device": name, "action": "off"}
    temp = re.search(r"(\d{2})\s*도", t)
    mode = None
    if "냉방" in t or "시원" in t:
        mode = "cool"
    elif "난방" in t or "따뜻" in t:
        mode = "heat"
    elif "자동" in t:
        mode = "auto"
    fan = None
    if re.search(r"(세게|강하게|강풍)", t):
        fan = "HIGH"
    elif re.search(r"(약하게|조용|미풍)", t):
        fan = "LOW"
    if re.search(r"(켜|전원|틀어)", t) or temp or mode or fan:
        action = {"device": name, "action": "climate"}
        if temp:
            action["temperature"] = int(temp.group(1))
        if mode:
            action["mode"] = mode
        if fan:
            action["fan"] = fan
        return action
    return None


def send_ir_key(device_id, key):
    body = {"capability": "irKey", "command": "SEND", "arguments": {"key": key}}
    path = f"/devices/{urllib.parse.quote(device_id, safe='')}/commands"
    status, _ = hejhome_request("POST", path, body)
    return status


def send_control(device_id, desired):
    path = f"/devices/{urllib.parse.quote(device_id, safe='')}/control"
    try:
        status, _ = hejhome_request("POST", path, {"desired": desired})
        return status
    except HejHomeError as e:
        # instance 는 상태 보고에만 실리는 경우가 있어, 400이면 instance 없이 한 번 더 시도한다.
        if e.status == 400 and any("instance" in item for item in desired):
            stripped = [{k: v for k, v in item.items() if k != "instance"} for item in desired]
            print("[헤이홈 제어] instance 없이 다시 시도")
            status, _ = hejhome_request("POST", path, {"desired": stripped})
            return status
        raise


def build_climate_desired(types, state, on, mode=None, temperature=None, fan=None):
    """IR 에어컨은 onOff·mode·targetTemperature·fanSpeed를 한 요청에 함께 보낸다.

    기기가 실제로 가진 능력만 desired에 담아 다른 기기(플러그 등)에 잘못된 값을 보내지 않는다.
    """
    state = state or {}
    current_mode = (state.get("mode") or {}).get("current")
    current_temp = (state.get("targetTemperature") or {}).get("celsius")
    current_fan = (state.get("fanSpeed") or {}).get("level")

    if temperature is None and current_temp is not None:
        temperature = current_temp
    mode = mode or current_mode
    fan = fan or current_fan

    desired = []
    if "onOff" in types:
        desired.append({"onOff": {"on": bool(on)}})

    sent_mode = None
    if "mode" in types:
        sent_mode = mode or "cool"
        mode_item = {"mode": {"current": sent_mode}}
        instance = (types.get("mode") or {}).get("instance")
        if instance:
            mode_item["instance"] = instance
        desired.append(mode_item)

    sent_temperature = None
    if "targetTemperature" in types and temperature is not None:
        sent_temperature = temperature
        desired.append({"targetTemperature": {"celsius": float(temperature)}})

    sent_fan = None
    if "fanSpeed" in types:
        sent_fan = fan or "AUTO"
        desired.append({"fanSpeed": {"level": sent_fan}})

    return desired, sent_mode, sent_temperature, sent_fan


def describe_ir_send(device_name, key, repeat=1):
    label = KEY_LABELS.get(key, key)
    if key == "power":
        return f"{device_name}에 전원 신호를 보냈어. 켜짐·꺼짐은 직접 확인해 줘."
    times = f"{repeat}번 " if repeat > 1 else ""
    return f"{device_name}에 {label} 신호를 {times}보냈어. 실제 반영은 확인이 안 돼."


def describe_climate(device_name, on, mode, temperature, fan):
    if not on:
        return f"{device_name}에 전원 끄기 신호를 보냈어. 잠시 뒤 앱에서 확인해 줘."
    pieces = []
    if temperature is not None:
        pieces.append(f"{float(temperature):g}도")
    if mode:
        pieces.append(MODE_LABELS.get(mode, str(mode)))
    if fan:
        pieces.append(f"풍량 {fan}")
    setting = " ".join(pieces) if pieces else "켜기"
    return f"{device_name}에 {setting} 설정을 보냈어. 잠시 뒤 앱에서 확인해 줘."


def hejhome_error_reply(error, device_name=None):
    prefix = f"{device_name} " if device_name else ""
    if error.status == 429:
        return "헤이홈 호출 한도를 넘었어. 잠깐 뒤에 다시 말해 줘."
    if error.status == 409:
        return f"{prefix}기기가 아직 준비되지 않았어. 잠깐 뒤에 다시 해 줘."
    if error.status in (401, 403):
        return "헤이홈 연결에 문제가 있어서 기기를 제어하지 못했어."
    if error.code == "DEVICE_OFFLINE" or error.status == 503:
        return f"{prefix}기기가 오프라인이거나 잠시 문제가 있어. 조금 뒤에 다시 해 줘."
    if error.status in (422, 501):
        return f"{prefix}기기는 그 동작을 지원하지 않아."
    if error.status == 404:
        return "헤이홈에서 그 기기를 찾지 못했어."
    return "지금은 기기 제어가 안 돼. 잠시 뒤 다시 말해 줘."


def execute_action(devices, action, text=""):
    """도구 호출(또는 규칙 해석) 결과를 실제 헤이홈 요청으로 옮기고, 안경에 띄울 문장을 돌려준다."""
    name = str((action or {}).get("device") or "").strip()
    device = find_device(devices, name)
    if not device:
        names = ", ".join(dev.get("name") for dev in devices)
        return f"그 기기를 찾지 못했어. 지금 제어할 수 있는 기기는 {names}야."

    device_name = device.get("name")
    types = {c.get("type"): c for c in device.get("capabilities") or [] if c.get("type")}
    act = str(action.get("action") or "").strip().lower()

    try:
        # LLM이 에어컨에 key=power를 고른 경우처럼 IR 키가 없는 기기는 전원 제어로 되돌린다
        if act == "key" and "irKey" not in types:
            chosen_key = str(action.get("key") or "").strip()
            if chosen_key == "power":
                act = "off" if re.search(r"(꺼|끄|off)", text or "") else "on"
            else:
                return f"{device_name}에는 그 키가 없어. 다시 말해 줘."

        if act == "key" or (act in ("on", "off") and "irKey" in types and "onOff" not in types):
            key = str(action.get("key") or "").strip()
            if act in ("on", "off") and not key:
                key = "power"
            supported = (types.get("irKey") or {}).get("values") or []
            if not key:
                return f"{device_name}에 어떤 키를 보낼지 몰랐어. 다시 말해 줘."
            if supported and key not in supported:
                return f"{device_name}에는 {key} 키가 없어. 다시 말해 줘."
            repeat = action.get("repeat") or 1
            try:
                repeat = max(1, min(HEJHOME_MAX_REPEAT, int(repeat)))
            except (TypeError, ValueError):
                repeat = 1
            for _ in range(repeat):
                send_ir_key(device.get("id"), key)
            return describe_ir_send(device_name, key, repeat)

        if act in ("on", "off", "climate"):
            if not ({"onOff", "mode", "targetTemperature", "fanSpeed"} & set(types)):
                return f"{device_name}는 켜고 끄는 기기가 아니야."
            on = act != "off"
            states = fetch_device_states()
            state = states.get(device.get("id")) or {}
            desired, mode, temperature, fan = build_climate_desired(
                types,
                state,
                on,
                mode=action.get("mode"),
                temperature=action.get("temperature"),
                fan=action.get("fan"),
            )
            send_control(device.get("id"), desired)
            hejhome_state_cache["fetched_at"] = 0.0  # 다음 조회는 새로 읽는다
            return describe_climate(device_name, on, mode, temperature, fan)

        return f"{device_name}에 무엇을 할지 몰랐어. 다시 말해 줘."
    except HejHomeError as e:
        print(f"[헤이홈 제어 오류] {e} (status={e.status}, code={e.code})")
        return hejhome_error_reply(e, device_name)


def build_control_tools(devices):
    names = [dev.get("name") for dev in devices if dev.get("name")]
    return [
        {
            "type": "function",
            "function": {
                "name": "control_device",
                "description": (
                    "헤이홈 스마트홈 기기를 제어합니다. 사용자가 가전을 켜거나 끄고, "
                    "온도·모드·풍량·채널·음량·방향을 바꾸라고 하면 호출하세요."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "device": {
                            "type": "string",
                            "enum": names,
                            "description": "제어할 기기 이름",
                        },
                        "action": {
                            "type": "string",
                            "enum": ["on", "off", "climate", "key"],
                            "description": (
                                "on/off는 전원, climate는 에어컨 설정(모드·온도·풍량), "
                                "key는 IR 키 하나(채널·음량·방향 등)"
                            ),
                        },
                        "mode": {
                            "type": "string",
                            "enum": ["cool", "heat", "auto"],
                            "description": "에어컨 모드",
                        },
                        "temperature": {
                            "type": "integer",
                            "minimum": 16,
                            "maximum": 30,
                            "description": "에어컨 목표 온도(섭씨)",
                        },
                        "fan": {
                            "type": "string",
                            "enum": ["AUTO", "LOW", "MEDIUM", "HIGH"],
                            "description": "에어컨 풍량",
                        },
                        "key": {
                            "type": "string",
                            "description": (
                                "IR 키 이름. 예: power, volume_up, volume down, channel_up, "
                                "channel_down, navigate_up, ok, back, 회전, 모드"
                            ),
                        },
                        "repeat": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": HEJHOME_MAX_REPEAT,
                            "description": "같은 키를 보낼 횟수",
                        },
                    },
                    "required": ["device", "action"],
                },
            },
        }
    ]


def choose_action_with_llm(api_key, conversation, system_prompt, devices, device_hint=None):
    """Groq 도구 호출로 제어 동작을 고른다. (action, text)를 돌려준다.

    도구 호출이 없으면 action은 None이고 text는 모델 답변이다. 호출 자체가 실패하면 둘 다 None.
    device_hint 를 주면 모델이 기기를 비워 돌려줘도 그 기기로 채운다.
    """
    if not api_key.startswith("gsk_") or not devices:
        return None, None
    messages = [{"role": "system", "content": system_prompt}] + conversation
    payload = {
        "model": GROQ_MODEL,
        "messages": messages,
        "temperature": 0.2,
        "max_tokens": 400,
        "tools": build_control_tools(devices),
        "tool_choice": "auto",
    }
    if GROQ_MODEL.startswith("openai/gpt-oss"):
        payload["reasoning_effort"] = "low"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        GROQ_URL,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=GROQ_TIMEOUT) as resp:
            result = json.loads(resp.read().decode("utf-8"))
        message = result["choices"][0]["message"]
        tool_calls = message.get("tool_calls") or []
        text = (message.get("content") or "").strip()
        if not tool_calls:
            return None, text
        arguments = tool_calls[0].get("function", {}).get("arguments") or "{}"
        try:
            action = json.loads(arguments)
        except json.JSONDecodeError:
            print(f"[헤이홈 도구 호출 해석 실패] {arguments[:200]}")
            return None, text
        if not isinstance(action, dict):
            return None, text
        if device_hint and not str(action.get("device") or "").strip():
            action["device"] = device_hint
        print(f"[헤이홈 도구 호출] {action}")
        return action, text
    except urllib.error.HTTPError as e:
        _record_groq_http_error(e, "tool")
        return None, None
    except Exception as e:
        print(f"[Groq 도구 호출 오류] {type(e).__name__}: {e}")
        _record_llm_error("groq", None, message=f"tool: {type(e).__name__}: {e}"[:200])
        return None, None


# ---------------------------------------------------------------------------
# 시스템 프롬프트
# ---------------------------------------------------------------------------


def build_system_prompt(
    weather_requested=False, weather_summary=None, now=None, air_summary=None, device_block=None
):
    now = now or kst_now()
    today = now.date()
    tomorrow = today + datetime.timedelta(days=1)
    day_after = today + datetime.timedelta(days=2)

    lines = [
        BASE_SYSTEM_PROMPT,
        "",
        "[지금 시각]",
        f"현재 시각은 {now.strftime('%Y-%m-%d %H:%M')} (KST, 한국 시간), {WEEKDAYS[now.weekday()]}요일입니다.",
        f"오늘은 {describe_date(now)}, 내일은 {describe_date(tomorrow)}, 모레는 {describe_date(day_after)}입니다.",
        "날짜 계산은 위 기준을 따르고, 지난 날짜를 오늘처럼 말하지 마세요.",
        "",
        "[기본 위치]",
        (
            f"사용자는 {DEFAULT_LOCATION}에 살고 있고, 기본 좌표는 "
            f"위도 {DEFAULT_LATITUDE:.4f}, 경도 {DEFAULT_LONGITUDE:.4f}입니다."
        ),
        "사용자가 다른 지역을 말하지 않고 날씨를 물으면 이 삼송동 기준으로 답하세요.",
    ]

    if weather_requested and weather_summary:
        lines += [
            "",
            "[실시간 날씨 데이터]",
            weather_summary,
            (
                "위 수치는 방금 받은 실제 예보입니다. 이 값을 근거로 답하고, "
                "없는 수치는 지어내지 마세요."
            ),
            "'내일 비 와?'처럼 물으면 내일 강수 시간대와 기온부터 말하세요.",
            (
                "'오늘 날씨 어때?'처럼 물으면 현재 기온과 하늘 상태를 먼저 말하고, "
                "오늘 범위는 그다음에 덧붙이세요."
            ),
            (
                "오늘 항목에 '남은 시간 기준'이라고 적혀 있으면, 오늘 하루 전체 최저·최고가 아니라 "
                "지금 이후 남은 시간의 범위이므로 답할 때도 그 점을 짧게 밝히세요."
            ),
        ]
    elif weather_requested:
        lines += [
            "",
            "[날씨 데이터 없음]",
            (
                "지금 실시간 날씨를 불러오지 못했습니다. 기온이나 강수 확률을 지어내지 말고, "
                "잠시 후 다시 물어봐 달라고 짧게 안내하세요. 기본 위치는 삼송동입니다."
            ),
        ]

    if air_summary:
        lines += [
            "",
            "[실시간 미세먼지 - Open-Meteo Air Quality] (환경부 기준 등급)",
            air_summary,
            "미세먼지나 초미세먼지를 물으면 이 수치와 등급으로 답하고, 없는 값은 지어내지 마세요.",
        ]
    elif weather_requested:
        lines += [
            "",
            "[미세먼지 데이터 없음]",
            (
                "미세먼지나 초미세먼지 농도를 물으면, 지금 수치는 조회되지 않는다고 짧게 밝히고 "
                "날씨 앱이나 에어코리아에서 확인해 달라고 안내하세요. 농도를 지어내지 마세요."
            ),
        ]

    if device_block:
        lines.append(device_block)

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 대화 처리
# ---------------------------------------------------------------------------


def normalize_content(content):
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        texts = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                texts.append(part["text"])
            elif isinstance(part, str):
                texts.append(part)
        return "\n".join(t for t in texts if t).strip()
    return ""


def extract_conversation(messages):
    """Even 앱이 보낸 messages에서 (마지막 유저 메시지 이전 대화, 마지막 유저 메시지)를 뽑는다."""
    cleaned = []
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role not in ("user", "assistant"):
            continue
        text = normalize_content(msg.get("content"))
        if not text:
            continue
        cleaned.append({"role": role, "content": text})

    while cleaned and cleaned[-1]["role"] != "user":
        cleaned.pop()

    if not cleaned:
        return [], ""

    user_text = cleaned[-1]["content"]
    prior = cleaned[:-1]
    return prior, user_text


def merge_consecutive(conversation):
    """같은 역할이 연달아 오면 하나로 합친다 (Gemini는 교대 형식을 요구한다)."""
    merged = []
    for msg in conversation:
        if merged and merged[-1]["role"] == msg["role"]:
            merged[-1] = {
                "role": msg["role"],
                "content": merged[-1]["content"] + "\n" + msg["content"],
            }
        else:
            merged.append({"role": msg["role"], "content": msg["content"]})
    return merged


def to_gemini_contents(conversation):
    contents = []
    for msg in conversation:
        role = "model" if msg["role"] == "assistant" else "user"
        contents.append({"role": role, "parts": [{"text": msg["content"]}]})
    return contents


# ---------------------------------------------------------------------------
# LLM 호출
# ---------------------------------------------------------------------------

# 마지막 외부 호출 오류 정보 (provider 별). /v1/debug/last-llm-error 로 확인한다.
# 진단용이라 키·payload·대화 내용은 담지 않는다.
last_llm_error = {}


def _record_llm_error(provider, status=None, code=None, err_type=None, message=None):
    last_llm_error[provider] = {
        "provider": provider,
        "status": status,
        "code": code,
        "type": err_type,
        "message": (message or "")[:300],
        "at": kst_now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _record_groq_http_error(error, stage):
    """HTTPError 본문을 읽어 기록한다. 재시도할 가치가 있으면 True."""
    raw = ""
    try:
        raw = error.read().decode("utf-8", errors="replace")
    except Exception:
        pass
    detail = {}
    try:
        body = json.loads(raw)
        err = body.get("error") if isinstance(body, dict) else None
        if isinstance(err, dict):
            detail = {
                "code": err.get("code"),
                "err_type": err.get("type"),
                "message": err.get("message"),
            }
    except Exception:
        pass
    _record_llm_error("groq", error.code, **detail)
    print(f"[Groq API 오류 {stage} {error.code}] {raw[:600]}")
    return error.code in RETRYABLE_GROQ_STATUSES


def _groq_reply(api_key, payload):
    """Groq 를 호출해 답변 본문을 돌려준다 (비어 있으면 빈 문자열)."""
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        GROQ_URL,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=GROQ_TIMEOUT) as resp:
        result = json.loads(resp.read().decode("utf-8"))
    message = result["choices"][0]["message"]
    return (message.get("content") or "").strip()


def llm_error_reply(status=None, code=None):
    """LLM 오류를 안경에 띄울 자연스러운 한국어로 바꾼다 (상태코드 노출 금지)."""
    if status == 413:
        return "질문이 너무 길었어. 짧게 다시 말해 줘."
    if status == 429 or code == "rate_limit_exceeded":
        return "AI가 잠깐 붐비네. 조금 있다가 다시 말해 줘."
    if status in (401, 403):
        return "AI 연결에 문제가 있어서 지금은 답할 수 없어. 잠시 뒤에 다시 해 줘."
    if status and status >= 500:
        return "AI 서버가 잠깐 불안정해. 조금 뒤에 다시 말해 줘."
    return "지금은 답을 못 만들었어. 다시 한 번 말해 줘."


def trim_conversation(conversation, budget=CONVERSATION_CHAR_BUDGET):
    """오래된 대화부터 덜어내 한 요청의 크기를 줄인다 (마지막 질문은 남긴다)."""
    trimmed = list(conversation or [])
    while len(trimmed) > 1 and sum(len(m.get("content") or "") for m in trimmed) > budget:
        trimmed.pop(0)
    return trimmed


def call_groq(api_key, conversation, system_prompt):
    """Groq 채팅 호출. 실패하면 자연스러운 한국어 안내로 돌려준다.

    Groq 무료 플랜은 요청 1건의 크기가 분당 토큰 한도(8,000)를 넘으면 413/400을 돌려주고,
    모델이 답을 비우는 경우도 있다. 그럴 때는 시스템 프롬프트와 마지막 질문만 담은
    작은 payload로 한 번 더 시도한다(간소화 재시도).
    """
    messages = [{"role": "system", "content": system_prompt}] + conversation
    payload = {
        "model": GROQ_MODEL,
        "messages": messages,
        "temperature": 0.7,
        "max_tokens": GROQ_MAX_OUTPUT_TOKENS,
    }
    if GROQ_MODEL.startswith("openai/gpt-oss"):
        payload["reasoning_effort"] = "low"

    try:
        reply = _groq_reply(api_key, payload)
        if reply:
            return reply, True
        print("[Groq 빈 응답] 간소화된 요청으로 다시 시도")
    except urllib.error.HTTPError as e:
        if not _record_groq_http_error(e, "chat"):
            return llm_error_reply(e.code), False
        print("[Groq] 간소화된 요청으로 다시 시도")
    except Exception as e:
        print(f"[Groq 연결 오류] {type(e).__name__}: {e}")
        _record_llm_error("groq", None, message=f"{type(e).__name__}: {e}"[:200])

    last_user = conversation[-1] if conversation else {"role": "user", "content": "안녕"}
    retry_payload = {
        "model": GROQ_MODEL,
        "messages": [{"role": "system", "content": BASE_SYSTEM_PROMPT}, last_user],
    }
    try:
        reply = _groq_reply(api_key, retry_payload)
        if reply:
            return reply, True
        return "지금 답을 만들지 못했어. 다시 한 번 말해 줘.", False
    except urllib.error.HTTPError as e:
        _record_groq_http_error(e, "chat-retry")
        return llm_error_reply(e.code), False
    except Exception as e:
        print(f"[Groq 연결 오류] {type(e).__name__}: {e}")
        _record_llm_error("groq", None, message=f"{type(e).__name__}: {e}"[:200])
        return "AI 서버에 잠깐 연결이 안 됐어. 조금 뒤에 다시 말해 줘.", False


def call_gemini(api_key, conversation, system_prompt):
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={api_key}"
    )
    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": to_gemini_contents(conversation),
        "generationConfig": {"temperature": 0.7, "maxOutputTokens": 400},
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read().decode("utf-8"))
        reply = result["candidates"][0]["content"]["parts"][0]["text"].strip()
        return reply, True
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        print(f"[Gemini API 오류 {e.code}] {err_body}")
        return f"제미나이 호출 중 오류가 발생했습니다. ({e.code})", False
    except Exception as e:
        print(f"[오류] {e}")
        return "제미나이 서버 연결 중 오류가 발생했습니다.", False


def call_llm(api_key, conversation, system_prompt):
    if api_key.startswith("gsk_"):
        return call_groq(api_key, conversation, system_prompt)
    return call_gemini(api_key, conversation, system_prompt)


# ---------------------------------------------------------------------------
# 설정
# ---------------------------------------------------------------------------


def get_local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def load_config():
    env_key = (os.environ.get("GROQ_API_KEY") or os.environ.get("GEMINI_API_KEY") or "").strip()
    env_token = os.environ.get("CONNECTION_TOKEN", "").strip()
    if env_key and env_token:
        return {"api_key": env_key, "connection_token": env_token}

    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        saved_key = cfg.get("api_key") or cfg.get("gemini_api_key")
        if saved_key and cfg.get("connection_token"):
            return {"api_key": saved_key, "connection_token": cfg["connection_token"]}

    api_key = env_key or input("API 키를 붙여넣고 Enter를 누르세요:\n> ").strip()
    while not api_key:
        api_key = input("API 키가 비어 있습니다. 다시 입력해 주세요:\n> ").strip()

    token = env_token or secrets.token_hex(12)
    cfg = {"api_key": api_key, "connection_token": token}
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    return cfg


# ---------------------------------------------------------------------------
# HTTP 서버
# ---------------------------------------------------------------------------


class CustomAgentHandler(http.server.BaseHTTPRequestHandler):
    server_version = SERVER_VERSION

    def _check_auth(self):
        expected = f"Bearer {self.server.connection_token}"
        auth = self.headers.get("Authorization", "")
        if auth != expected:
            self._send_json(401, {"error": "Unauthorized"})
            return False
        return True

    def _send_json(self, status, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/health"):
            self._send_json(
                200, {"status": "ok", "service": "even-g2-agent", "version": SERVER_VERSION}
            )
            return
        if path == "/v1/debug/last-llm-error":
            if not self._check_auth():
                return
            self._send_json(200, last_llm_error or {})
            return
        if path == "/v1/models":
            if not self._check_auth():
                return
            self._send_json(200, {"object": "list", "data": [{"id": "even-ai"}]})
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        path = self.path.split("?")[0]
        if path != "/v1/chat/completions":
            self._send_json(404, {"error": "Not found"})
            return
        if not self._check_auth():
            return

        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            req_json = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            self._send_json(400, {"error": "Invalid JSON"})
            return

        messages = req_json.get("messages", []) or []
        prior, user_text = extract_conversation(messages)
        if not user_text:
            user_text = "안녕하세요"
            prior = []

        weather_requested = needs_weather(user_text)
        weather_summary = fetch_weather_summary() if weather_requested else None
        air_summary = fetch_air_quality_summary() if needs_air_quality(user_text) else None

        devices = fetch_devices() if hejhome_enabled() else []
        device_block_tool = None
        device_block_plain = None
        if devices:
            states = fetch_device_states() if needs_device_state(user_text) else None
            device_block_tool = build_device_block(devices, states, tool_mode=True)
            device_block_plain = build_device_block(devices, states, tool_mode=False)

        system_prompt = build_system_prompt(
            weather_requested, weather_summary, air_summary=air_summary, device_block=device_block_tool
        )
        plain_prompt = build_system_prompt(
            weather_requested, weather_summary, air_summary=air_summary, device_block=device_block_plain
        )

        with history_lock:
            history_snapshot = list(chat_history)
        base = prior if prior else history_snapshot
        conversation = trim_conversation(
            merge_consecutive(
                [dict(m) for m in base[-MAX_CONTEXT_MESSAGES:]]
                + [{"role": "user", "content": user_text}]
            )
        )

        print(f"\n[안경 질문] {user_text}")
        if weather_requested:
            print(f"[날씨 주입] {'성공' if weather_summary else '실패'}")
        if needs_air_quality(user_text):
            print(f"[미세먼지 주입] {'성공' if air_summary else '실패'}")
        if devices:
            print(f"[헤이홈 기기 주입] {len(devices)}대")

        reply = None
        ok = True
        intent = detect_control_intent(user_text, devices, conversation) if devices else {"kind": "none"}

        if intent["kind"] == "ambiguous":
            # 제어 요청인데 어느 기기인지 모를 때: LLM·도구 호출 없이 짧게 되묻는다
            reply = clarify_reply(user_text, devices)
            print(f"[헤이홈 기기 되묻기] {reply}")
        elif intent["kind"] == "control":
            target = intent.get("device") or {}
            target_name = target.get("name")
            control_prompt = system_prompt
            if target_name and intent.get("source") != "name":
                control_prompt = (
                    system_prompt
                    + f"\n\n[이번 요청의 대상 기기]\n사용자가 기기 이름을 말하지 않았지만 '{target_name}'로 정해졌습니다. "
                    f"control_device 도구의 device는 '{target_name}'로 하세요."
                )
            action, llm_text = choose_action_with_llm(
                self.server.api_key,
                conversation,
                control_prompt,
                devices,
                device_hint=target_name,
            )
            if action:
                if target_name and not str(action.get("device") or "").strip():
                    action["device"] = target_name
                reply = execute_action(devices, action, user_text)
            else:
                fallback = parse_device_command(user_text, devices, device=target)
                if fallback:
                    print(f"[헤이홈 규칙 해석] {fallback}")
                    reply = execute_action(devices, fallback, user_text)
                elif llm_text:
                    reply = llm_text
                else:
                    groq_error = last_llm_error.get("groq") or {}
                    reply = llm_error_reply(groq_error.get("status"), groq_error.get("code"))

        if not reply:
            reply, ok = call_llm(self.server.api_key, conversation, plain_prompt)
        print(f"[AI 답변] {reply}")

        if ok:
            with history_lock:
                chat_history.append({"role": "user", "content": user_text})
                chat_history.append({"role": "assistant", "content": reply})
                if len(chat_history) > MAX_HISTORY_MESSAGES:
                    del chat_history[: len(chat_history) - MAX_HISTORY_MESSAGES]

        self._send_json(
            200,
            {"choices": [{"message": {"role": "assistant", "content": reply}}]},
        )

    def log_message(self, format, *args):
        pass


def main():
    cfg = load_config()
    local_ip = get_local_ip()

    server = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), CustomAgentHandler)
    server.api_key = cfg["api_key"]
    server.connection_token = cfg["connection_token"]

    print("\n" + "=" * 55)
    print("  이븐 G2 커스텀 에이전트 서버가 실행 중입니다!")
    print("=" * 55)
    print(f"  Even 앱 [URL]   : http://{local_ip}:{PORT}/v1/chat/completions")
    print(f"  Even 앱 [Token] : {cfg['connection_token']}")
    print("=" * 55)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n서버를 종료합니다.")
        server.server_close()


if __name__ == "__main__":
    main()
