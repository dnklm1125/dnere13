import http.server
import json
import os
import secrets
import socket
import urllib.error
import urllib.request

CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
PORT = int(os.environ.get("PORT", "8000"))
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
SYSTEM_PROMPT = (
    "당신은 이븐 리얼리티즈 G2 스마트 안경에 연결된 AI 비서입니다. "
    "안경의 작은 초록색 화면에 텍스트만 표시되므로, 마크다운 기호(*, #, **) 없이 "
    "자연스러운 한국어로 짧고 명확하게 핵심만 1~3문장으로 답하세요."
)

chat_history = []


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


def call_groq(api_key, user_text):
    global chat_history
    chat_history.append({"role": "user", "content": user_text})
    if len(chat_history) > 20:
        chat_history = chat_history[-20:]

    messages = [{"role": "system", "content": SYSTEM_PROMPT}] + chat_history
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
            "User-Agent": "EvenG2Agent/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read().decode("utf-8"))
        reply = result["choices"][0]["message"]["content"].strip()
        chat_history.append({"role": "assistant", "content": reply})
        return reply
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        print(f"[Groq API 오류 {e.code}] {err_body}")
        if chat_history and chat_history[-1]["role"] == "user":
            chat_history.pop()
        return f"AI 호출 중 오류가 발생했습니다. ({e.code})"
    except Exception as e:
        print(f"[오류] {e}")
        if chat_history and chat_history[-1]["role"] == "user":
            chat_history.pop()
        return "AI 서버 연결 중 오류가 발생했습니다."


def call_gemini(api_key, user_text):
    global chat_history
    chat_history.append({"role": "user", "parts": [{"text": user_text}]})
    if len(chat_history) > 20:
        chat_history = chat_history[-20:]

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={api_key}"
    )
    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": chat_history,
        "generationConfig": {"temperature": 0.7, "maxOutputTokens": 400},
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read().decode("utf-8"))
        reply = result["candidates"][0]["content"]["parts"][0]["text"].strip()
        chat_history.append({"role": "model", "parts": [{"text": reply}]})
        return reply
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        print(f"[Gemini API 오류 {e.code}] {err_body}")
        if chat_history and chat_history[-1]["role"] == "user":
            chat_history.pop()
        return f"제미나이 호출 중 오류가 발생했습니다. ({e.code})"
    except Exception as e:
        print(f"[오류] {e}")
        if chat_history and chat_history[-1]["role"] == "user":
            chat_history.pop()
        return "제미나이 서버 연결 중 오류가 발생했습니다."


def call_llm(api_key, user_text):
    if api_key.startswith("gsk_"):
        return call_groq(api_key, user_text)
    return call_gemini(api_key, user_text)


class CustomAgentHandler(http.server.BaseHTTPRequestHandler):
    server_version = "EvenG2Agent/1.1"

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

        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        try:
            req_json = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_json(400, {"error": "Invalid JSON"})
            return

        messages = req_json.get("messages", [])
        user_text = ""
        for msg in reversed(messages):
            if msg.get("role") == "user":
                content = msg.get("content", "")
                if isinstance(content, str):
                    user_text = content.strip()
                break

        if not user_text:
            user_text = "안녕하세요"

        print(f"\n[안경 질문] {user_text}")
        reply = call_llm(self.server.api_key, user_text)
        print(f"[AI 답변] {reply}")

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
