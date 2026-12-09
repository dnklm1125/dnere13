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
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")

KST = datetime.timezone(datetime.timedelta(hours=9))
WEEKDAYS = ["월", "화", "수", "목", "금", "토", "일"]

DEFAULT_LOCATION = "경기도 고양시 덕양구 삼송동"
DEFAULT_LATITUDE = 37.6550
DEFAULT_LONGITUDE = 126.8943
WEATHER_TIMEOUT = 4
WEATHER_CACHE_SECONDS = 600
MAX_CONTEXT_MESSAGES = 12
MAX_HISTORY_MESSAGES = 20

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

chat_history = []
history_lock = threading.Lock()
weather_cache = {"fetched_at": 0.0, "summary": None}
air_cache = {"fetched_at": 0.0, "summary": None}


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
# 날씨 (Open-Meteo)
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


def fetch_weather_summary(force=False):
    """Open-Meteo에서 삼송동 날씨를 받아 요약 문자열로 돌려준다. 실패하면 None."""
    now_ts = time.time()
    cached = weather_cache.get("summary")
    if not force and cached and now_ts - weather_cache.get("fetched_at", 0) < WEATHER_CACHE_SECONDS:
        return cached

    try:
        req = urllib.request.Request(
            WEATHER_URL,
            headers={"User-Agent": "EvenG2Agent/1.2"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=WEATHER_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        summary = format_weather(data)
    except Exception as e:  # 타임아웃 · 네트워크 · JSON 오류 모두 여기서 흡수
        print(f"[날씨 API 오류] {e}")
        return None

    weather_cache["summary"] = summary
    weather_cache["fetched_at"] = now_ts
    return summary


def fetch_air_quality_summary(force=False):
    """Open-Meteo 대기질 API로 삼송동 미세먼지를 받아 요약한다. 실패하면 None."""
    now_ts = time.time()
    cached = air_cache.get("summary")
    if not force and cached and now_ts - air_cache.get("fetched_at", 0) < WEATHER_CACHE_SECONDS:
        return cached

    try:
        req = urllib.request.Request(
            AIR_QUALITY_URL,
            headers={"User-Agent": "EvenG2Agent/1.2"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=WEATHER_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        summary = format_air_quality(data)
    except Exception as e:
        print(f"[대기질 API 오류] {e}")
        return None

    if not summary:
        return None
    air_cache["summary"] = summary
    air_cache["fetched_at"] = now_ts
    return summary


# ---------------------------------------------------------------------------
# 시스템 프롬프트
# ---------------------------------------------------------------------------


def build_system_prompt(
    weather_requested=False, weather_summary=None, now=None, air_summary=None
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
            "[실시간 날씨 데이터 - Open-Meteo]",
            weather_summary,
            (
                "위 수치는 방금 받은 실제 예보입니다. 이 값을 근거로 답하고, "
                "없는 수치는 지어내지 마세요."
            ),
            "'내일 비 와?'처럼 물으면 내일 강수 시간대와 기온부터 말하세요.",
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


def call_groq(api_key, conversation, system_prompt):
    messages = [{"role": "system", "content": system_prompt}] + conversation
    payload = {
        "model": GROQ_MODEL,
        "messages": messages,
        "temperature": 0.7,
        "max_tokens": 800,
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        "https://api.groq.com/openai/v1/chat/completions",
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "EvenG2Agent/1.2",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read().decode("utf-8"))
        reply = result["choices"][0]["message"]["content"].strip()
        return reply, True
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        print(f"[Groq API 오류 {e.code}] {err_body}")
        return f"AI 호출 중 오류가 발생했습니다. ({e.code})", False
    except Exception as e:
        print(f"[오류] {e}")
        return "AI 서버 연결 중 오류가 발생했습니다.", False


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
        headers={"Content-Type": "application/json", "User-Agent": "EvenG2Agent/1.2"},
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
    server_version = "EvenG2Agent/1.2"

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
            self._send_json(200, {"status": "ok", "service": "even-g2-agent"})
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
        system_prompt = build_system_prompt(
            weather_requested, weather_summary, air_summary=air_summary
        )

        with history_lock:
            history_snapshot = list(chat_history)
        base = prior if prior else history_snapshot
        conversation = merge_consecutive(
            [dict(m) for m in base[-MAX_CONTEXT_MESSAGES:]] + [{"role": "user", "content": user_text}]
        )

        print(f"\n[안경 질문] {user_text}")
        if weather_requested:
            print(f"[날씨 주입] {'성공' if weather_summary else '실패'}")
        if needs_air_quality(user_text):
            print(f"[미세먼지 주입] {'성공' if air_summary else '실패'}")
        reply, ok = call_llm(self.server.api_key, conversation, system_prompt)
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
