#!/usr/bin/env python3
"""
NV-AI Server — proxy NVIDIA API cho chat AI.
Ch? dùng th? vi?n chu?n Python 3 (KHÔNG c?n pip install).

Usage:
  set NVIDIA_API_KEY=nvapi-...
  python server.py

Endpoints:
  GET  /            -> ki?m tra server s?ng
  GET  /models      -> danh sách model chat
  GET  /models?all=1-> t?t c? model
  POST /chat        -> chat stream (g?i plain text, nh?n SSE)
  POST /reset       -> xoá l?ch s? phiên

Header:
  X-Session : id phiên chat
  X-Model   : model name
  X-Token   : m?t kh?u (n?u AI_TOKEN du?c d?t)

Deploy public:
  cloudflared tunnel run nvai
"""
import os, sys, json, time
from urllib import request as urlrequest
from urllib.error import HTTPError, URLError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.stdout.reconfigure(encoding="utf-8")

BASE = "https://integrate.api.nvidia.com/v1"
API_KEY = os.environ.get("NVIDIA_API_KEY", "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")
DEFAULT_MODEL = os.environ.get("AI_MODEL", "meta/llama-3.1-70b-instruct")
TOKEN = os.environ.get("AI_TOKEN", "")
PORT = int(os.environ.get("PORT", "9090"))
SYSTEM_PROMPT = os.environ.get("AI_SYSTEM", "B?n là tr? lý AI h?u ích. Tr? l?i rõ ràng, chính xác b?ng ti?ng Vi?t.")
MAX_TOKENS = int(os.environ.get("AI_MAX_TOKENS", "2048"))
RATE_LIMIT = int(os.environ.get("AI_RATE_LIMIT", "30"))  # yêu c?u/phút/IP

sessions = {}
rate_map = {}

_NON_CHAT = (
    "embed", "rerank", "ranking", "reward", "guard", "safety",
    "moderation", "ocr", "parse", "retriev", "translate", "riva",
    "tts", "asr", "stt", "diffusion", "flux", "sana", "florence",
    "deplot", "paddle", "clip", "reranker", "nemoguard",
    "bge", "gte", "arctic-embed", "e5-",
)

def is_chat_model(model_id):
    mid = model_id.lower()
    return not any(k in mid for k in _NON_CHAT)

def fetch_models(show_all=False):
    req = urlrequest.Request(BASE + "/models", method="GET")
    req.add_header("Authorization", "Bearer " + API_KEY)
    with urlrequest.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    ids = [m["id"] for m in data.get("data", [])]
    if not show_all:
        ids = [i for i in ids if is_chat_model(i)]
    return sorted(ids)


class Handler(BaseHTTPRequestHandler):
    def _rate_limit(self):
        ip = self.client_address[0]
        now = time.time()
        rate_map[ip] = [t for t in rate_map.get(ip, []) if now - t < 60]
        if len(rate_map[ip]) >= RATE_LIMIT:
            return True
        rate_map[ip].append(now)
        return False

    def _auth_ok(self):
        return (not TOKEN) or self.headers.get("X-Token", "") == TOKEN

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Session, X-Model, X-Token")

    def _send(self, code, text):
        data = text.encode("utf-8")
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _serve_file(self, filename):
        try:
            with open(os.path.join(os.path.dirname(__file__), filename), "rb") as f:
                data = f.read()
            self.send_response(200)
            self._cors()
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except Exception:
            self._send(404, "Not found.")

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):
        if self.path in ("/", ""):
            self._send(200, "NV-AI server dang chay. POST /chat de hoi, GET /models de xem model.")
            return
        if self.path in ("/ai.ps1", "/ai.sh"):
            self._serve_file(self.path.lstrip("/"))
            return
        if not self._auth_ok():
            self._send(401, "Sai token.")
            return
        if self.path.startswith("/models"):
            show_all = "all=1" in self.path
            try:
                ids = fetch_models(show_all)
            except HTTPError as e:
                self._send(502, "Loi NVIDIA (%d): %s" % (e.code, e.read().decode("utf-8", "ignore")))
                return
            except URLError as e:
                self._send(502, "Khong ket noi duoc NVIDIA: %s" % e.reason)
                return
            self._send(200, "\n".join(ids))
            return
        self._send(404, "Not found.")

    def do_POST(self):
        if self._rate_limit():
            self._send(429, "Qua nhieu yeu cau. Thu lai sau.")
            return
        if not self._auth_ok():
            self._send(401, "Sai token.")
            return

        length = int(self.headers.get("Content-Length", "0"))
        raw_bytes = self.rfile.read(length)
        try:
            prompt = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            prompt = raw_bytes.decode("latin-1")
        prompt = prompt.strip()
        session_id = self.headers.get("X-Session", "default")
        model = self.headers.get("X-Model", "").strip() or DEFAULT_MODEL

        if self.path == "/reset":
            sessions.pop(session_id, None)
            self._send(200, "Da xoa lich su phien.")
            return

        if not prompt:
            self._send(400, "Noi dung rong.")
            return

        history = sessions.get(session_id)
        if history is None:
            history = [{"role": "system", "content": SYSTEM_PROMPT}]
        history.append({"role": "user", "content": prompt})

        payload = {
            "model": model,
            "messages": history,
            "temperature": 0.6,
            "top_p": 0.9,
            "max_tokens": MAX_TOKENS,
            "stream": True,
        }
        data = json.dumps(payload).encode("utf-8")
        req = urlrequest.Request(BASE + "/chat/completions", data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", "Bearer " + API_KEY)

        try:
            upstream = urlrequest.urlopen(req, timeout=120)
        except HTTPError as e:
            err_body = e.read().decode("utf-8", "ignore")
            self._send(502, "Loi NVIDIA (%d): %s" % (e.code, err_body))
            history.pop()
            return
        except URLError as e:
            self._send(502, "Khong ket noi duoc NVIDIA: %s" % e.reason)
            history.pop()
            return

        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()

        full = []
        try:
            for raw in upstream:
                line = raw.decode("utf-8", "ignore").strip()
                if not line.startswith("data:"):
                    continue
                chunk = line[5:].strip()
                if chunk == "[DONE]":
                    break
                try:
                    obj = json.loads(chunk)
                    delta = obj["choices"][0]["delta"].get("content", "")
                except Exception:
                    continue
                if delta:
                    full.append(delta)
                    self.wfile.write(delta.encode("utf-8"))
                    self.wfile.flush()
        except Exception:
            pass
        finally:
            upstream.close()

        answer = "".join(full)
        history.append({"role": "assistant", "content": answer})
        if len(history) > 21:
            history = [history[0]] + history[-20:]
        sessions[session_id] = history

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    if not API_KEY:
        raise SystemExit("Chua dat NVIDIA_API_KEY. Chay: set NVIDIA_API_KEY=nvapi-...")
    print("NV-AI server: http://0.0.0.0:%d" % PORT)
    print("Model mac dinh: %s" % DEFAULT_MODEL)
    print("Mat khau (AI_TOKEN): %s" % ("CO" if TOKEN else "khong"))
    print("Rate limit: %s yeu cau/phut/IP" % RATE_LIMIT)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
