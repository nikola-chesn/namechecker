#!/usr/bin/env python3
"""Local batch brand-name checker. Python 3.10+, standard library only."""
import concurrent.futures as futures
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SOCIAL = {
    "instagram": "https://www.instagram.com/{}/",
    "facebook": "https://www.facebook.com/{}",
    "pinterest": "https://www.pinterest.com/{}/",
}
LOCKS = {key: threading.Lock() for key in (*SOCIAL, "com")}
LAST = {key: 0.0 for key in LOCKS}
INTERVAL = 1.5
MAX_NAMES = 100
CACHE = {}
CACHE_LOCK = threading.Lock()
PROVIDERS = {key: futures.ThreadPoolExecutor(max_workers=1) for key in (*SOCIAL, "ee", "com")}
DNS_POOL = futures.ThreadPoolExecutor(max_workers=4)

def normalize(raw):
    name = raw.strip()
    # Only ASCII labels are accepted. Preserve the original for display.
    handle = re.sub(r"[\s-]+", "", name).lower()
    domain = re.sub(r"[\s-]+", "-", name).lower()
    return name, handle, domain

def valid_handle(handle, platform):
    if platform == "instagram":
        return bool(re.fullmatch(r"[a-z0-9._]{1,30}", handle)) and not (
            handle.startswith(".") or handle.endswith(".") or ".." in handle)
    if platform == "facebook":
        # Facebook usernames: letters, digits and dots, at least 5 characters.
        return bool(re.fullmatch(r"[a-z0-9.]{5,50}", handle)) and not (
            handle.startswith(".") or handle.endswith(".") or ".." in handle)
    # Pinterest: letters, digits and underscores, 3-30 characters.
    return bool(re.fullmatch(r"[a-z0-9_]{3,30}", handle))

def valid_domain(label):
    # "--" in positions 3-4 is reserved for IDN (xn--) labels, which are not supported here.
    return bool(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)) and label[2:4] != "--"

def result(status, detail, url):
    return {"status": status, "detail": detail, "url": url}

class Metadata(HTMLParser):
    def __init__(self):
        super().__init__()
        self.canonical = ""
        self.ogurl = ""
        self.ogtype = ""
        self.title = ""
        self.in_title = False
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "link" and "canonical" in a.get("rel", "").lower().split():
            self.canonical = a.get("href", "")
        if tag == "meta":
            key = a.get("property", "").lower()
            if key == "og:url": self.ogurl = a.get("content", "")
            if key == "og:type": self.ogtype = a.get("content", "").lower()
        if tag == "title": self.in_title = True
    def handle_endtag(self, tag):
        if tag == "title": self.in_title = False
    def handle_data(self, data):
        if self.in_title: self.title += data

def classify_social(platform, handle, code, final_url, body):
    """Only strong profile metadata counts as found. Public absence is tentative."""
    if code in (401, 403, 429) or code >= 500:
        return "unknown", f"Сайт ограничил проверку или недоступен (HTTP {code})."
    parsed = urllib.parse.urlparse(final_url)
    host = (parsed.hostname or "").lower()
    expected = {"instagram": "instagram.com", "facebook": "facebook.com", "pinterest": "pinterest.com"}[platform]
    if host != expected and not host.endswith("." + expected):
        return "unknown", "Перенаправление на другой сайт."
    if code == 404:
        return "missing", "Публичная страница не найдена (HTTP 404)."
    if code != 200:
        return "unknown", f"Неожиданный ответ HTTP {code}."
    lower = body.lower()
    if any(s in lower for s in ("captcha", "challenge_required", "checkpoint", "verify you are human", "log in to continue")):
        return "unknown", "Страница входа или проверка доступа."
    path = parsed.path.strip("/").lower()
    if path != handle:
        return "unknown", "Сайт перенаправил на другую страницу."
    meta = Metadata()
    try:
        meta.feed(body)
    except Exception:
        return "unknown", "Не удалось разобрать страницу."
    def matches(url):
        p = urllib.parse.urlparse(url)
        h = (p.hostname or "").lower()
        return (h == expected or h.endswith("." + expected)) and p.path.strip("/").lower() == handle
    if (matches(meta.canonical) or matches(meta.ogurl)) and meta.ogtype == "profile" and handle in meta.title.lower():
        return "found", "Найдены метаданные публичного профиля."
    return "unknown", "Ответ не подтверждает наличие или отсутствие профиля."

def fetch(key, url):
    # Serialize requests to each provider and leave a minimum interval.
    with LOCKS[key]:
        wait = INTERVAL - (time.monotonic() - LAST[key])
        if wait > 0: time.sleep(wait)
        LAST[key] = time.monotonic()
        req = urllib.request.Request(url, headers={
            "User-Agent": "NorthNameChecker/1.0 (local availability research)",
            "Accept": "text/html,application/json;q=0.9,*/*;q=0.5",
        })
        try:
            with urllib.request.urlopen(req, timeout=9) as response:
                return response.status, response.geturl(), response.read(1500000).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.geturl(), ""
        except (OSError, ValueError, TimeoutError, urllib.error.URLError):
            return 0, url, ""

def social_check(platform, handle):
    url = SOCIAL[platform].format(urllib.parse.quote(handle, safe="._"))
    if not valid_handle(handle, platform):
        return result("invalid", "Имя не соответствует поддерживаемому формату.", url)
    code, final, body = fetch(platform, url)
    if not code:
        return result("unknown", "Нет соединения с сайтом.", url)
    status, detail = classify_social(platform, handle, code, final, body)
    return result(status, detail, url)

def dns_check(domain):
    try:
        socket.getaddrinfo(domain, 443, type=socket.SOCK_STREAM)
        return True
    except (OSError, UnicodeError):
        return False

def domain_check(label, tld):
    domain = label + "." + tld
    url = "https://www.internet.ee/" if tld == "ee" else "https://lookup.icann.org/en/lookup?name=" + urllib.parse.quote(domain)
    if not valid_domain(label):
        return result("invalid", "Некорректная доменная метка.", url)
    if tld == "com":
        code, _, body = fetch("com", "https://rdap.verisign.com/com/v1/domain/" + domain)
        if code == 200:
            try:
                obj = json.loads(body)
                if obj.get("ldhName", "").lower() == domain:
                    return result("found", "Домен найден в реестре Verisign.", url)
            except (ValueError, AttributeError):
                pass
        if code == 404:
            return result("missing", "Запись не найдена в RDAP. Подтвердите у регистратора.", url)
        return result("unknown", f"Реестр недоступен или ограничил запрос (HTTP {code or '—'}).", url)
    # .ee WHOIS terms restrict reuse. DNS is only a signal, never proof of availability.
    task = DNS_POOL.submit(dns_check, domain)
    try:
        resolved = task.result(timeout=5)
    except futures.TimeoutError:
        resolved = False
    if resolved:
        return result("signal", "Есть DNS-запись адреса. Проверьте регистрацию в реестре .ee.", url)
    return result("unknown", "Адрес в DNS не найден или запрос не удался. Проверьте реестр .ee.", url)

def cached_check(kind, value):
    key = (kind, value)
    with CACHE_LOCK:
        item = CACHE.get(key)
        if item and time.monotonic() - item[0] < 300:
            return item[1]
    value_result = social_check(kind, value) if kind in SOCIAL else domain_check(value, kind)
    with CACHE_LOCK:
        if len(CACHE) > 2000: CACHE.clear()
        CACHE[key] = (time.monotonic(), value_result)
    return value_result

def check_name(raw, checks):
    name, handle, label = normalize(raw)
    jobs = {k: PROVIDERS[k].submit(cached_check, k, handle if k in SOCIAL else label) for k in checks}
    results = {}
    for key, job in jobs.items():
        try:
            results[key] = job.result()
        except Exception:
            results[key] = result("unknown", "Ошибка проверки.", "")
    return {"name": name, "handle": handle, "domain": label, "results": results}

# Separate workers avoid waiting on the same executor used for network requests.
ROWS = futures.ThreadPoolExecutor(max_workers=12)
ALL_CHECKS = set(SOCIAL) | {"ee", "com"}

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass
    def do_GET(self):
        if self.path not in ("/", "/index.html"):
            self.send_error(404)
            return
        data = (ROOT / "index.html").read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)
    def do_POST(self):
        if self.path != "/api/check":
            self.send_error(404)
            return
        # Reject cross-origin browser requests to this local server.
        origin = self.headers.get("Origin")
        if origin and urllib.parse.urlparse(origin).netloc != self.headers.get("Host"):
            self.send_error(403)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 20000: raise ValueError()
            data = json.loads(self.rfile.read(size))
            names = data["names"]
            checks = data["checks"]
            if not isinstance(names, list) or not 1 <= len(names) <= MAX_NAMES: raise ValueError()
            if not all(isinstance(n, str) and 0 < len(n.strip()) <= 80 for n in names): raise ValueError()
            if not isinstance(checks, list) or not checks or not set(checks) <= ALL_CHECKS: raise ValueError()
            checks = list(dict.fromkeys(checks))
        except (ValueError, KeyError, TypeError):
            self.send_error(400, "Invalid request")
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        pending = [ROWS.submit(check_name, n, checks) for n in names]
        try:
            for job in futures.as_completed(pending):
                row = job.result()
                self.wfile.write((json.dumps(row, ensure_ascii=False) + "\n").encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            for job in pending: job.cancel()

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="Открыть браузер")
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Откройте http://127.0.0.1:{args.port} в браузере", flush=True)
    if args.open:
        import webbrowser
        threading.Timer(0.5, lambda: webbrowser.open(f"http://127.0.0.1:{args.port}")).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()
