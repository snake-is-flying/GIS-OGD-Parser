"""Сеанс Chrome с отдельным профилем и ручным входом в ГИСОГД."""
import json
import os
from pathlib import Path
import platform
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

from parser_core import AccessError, SITE, checkpoints

CHROME_PORT = 9222
LOCAL_HTTP = build_opener(ProxyHandler({}))


def app_home():
    roots = {
        "Windows": Path(os.environ.get("LOCALAPPDATA", str(Path.home()))),
        "Darwin": Path.home() / "Library" / "Application Support",
    }
    return roots.get(platform.system(), Path.home() / ".local" / "share") / "GISOGD Parser"


def local_json(path):
    with LOCAL_HTTP.open(f"http://127.0.0.1:{CHROME_PORT}{path}", timeout=3) as response:
        return json.load(response)


def debugger_url(value, kind):
    url = urlsplit(value)
    if (url.scheme == "ws" and url.netloc == f"127.0.0.1:{CHROME_PORT}"
            and url.path.startswith(f"/devtools/{kind}/")):
        return url.geturl()
    return None


FETCH = r"""(async () => {
    const timer = new AbortController();
    const timeout = setTimeout(() => timer.abort(), 55000);
    try {
        const response = await fetch(URL_HERE, {
            credentials: "same-origin", signal: timer.signal,
            headers: HEADER_HERE
        });
        const content = response.headers.get("content-type") || "";
        if (!response.ok || new URL(response.url).hostname !== location.hostname)
            return {status: response.status, redirected: response.redirected};
        if (content.includes("text/html"))
            return {status: response.status, html: true};
        if (!BINARY_HERE)
            return {status: response.status, body: await response.text()};
        const bytes = new Uint8Array(await response.arrayBuffer());
        const chunks = [];
        for (let i = 0; i < bytes.length; i += 32768)
            chunks.push(String.fromCharCode(...bytes.subarray(i, i + 32768)));
        return {status: response.status, body: btoa(chunks.join(""))};
    } catch (error) {
        return {network: String(error)};
    } finally {
        clearTimeout(timeout);
    }
})()"""


class Chrome:
    def __init__(self, cancel):
        self.cancel = cancel
        self.connection = None
        self.seq = 0

    def __enter__(self):
        return self

    def connect(self):
        from websocket import create_connection

        try:
            version = local_json("/json/version")
            if not debugger_url(version["webSocketDebuggerUrl"], "browser"):
                raise ValueError("Некорректный адрес Chrome DevTools.")
            tabs = local_json("/json/list")
            if not isinstance(tabs, list):
                raise ValueError("Chrome не вернул список вкладок.")
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise AccessError(
                f"Chrome недоступен на 127.0.0.1:{CHROME_PORT}. Закрой Chrome и запусти его "
                "из командной строки по README или через Chrome-macOS.command / Chrome-Windows.cmd."
            ) from exc
        for tab in tabs:
            if not isinstance(tab, dict) or tab.get("type") != "page":
                continue
            url = urlsplit(tab.get("url", ""))
            ws_url = debugger_url(tab.get("webSocketDebuggerUrl", ""), "page")
            if url.scheme == "https" and url.netloc == "gisogd.mos.ru" and ws_url:
                self.connection = create_connection(ws_url, timeout=65, suppress_origin=True)
                return
        raise AccessError("Открой gisogd.mos.ru вручную в Chrome, запущенном из командной строки, войди и повтори выгрузку.")

    def __exit__(self, *_exc):
        if self.connection:
            self.connection.close()
            self.connection = None

    def evaluate(self, expression):
        if self.connection is None:
            self.connect()
        self.seq += 1
        self.connection.send(json.dumps({
            "id": self.seq, "method": "Runtime.evaluate",
            "params": {"expression": expression, "awaitPromise": True, "returnByValue": True},
        }))
        while True:
            message = json.loads(self.connection.recv())
            if message.get("id") == self.seq:
                break
        result = message.get("result", {})
        if "error" in message or "exceptionDetails" in result:
            raise RuntimeError("Chrome не выполнил запрос. Проверь вкладку ГИСОГД.")
        return result["result"]["value"]

    def fetch(self, url, binary=False):
        if urlsplit(url).netloc != "gisogd.mos.ru" or not url.startswith(SITE + "/"):
            raise ValueError("Разрешены только запросы к ГИСОГД.")
        headers = ({"Accept": "*/*"} if binary else
                   {"Accept": "application/json,text/javascript,*/*", "X-Requested-With": "XMLHttpRequest"})
        expression = (
            FETCH.replace("URL_HERE", json.dumps(url))
            .replace("HEADER_HERE", json.dumps(headers))
            .replace("BINARY_HERE", json.dumps(binary))
        )
        attempts = 1 if binary else 4
        for attempt in range(attempts):
            checkpoints(self.cancel)
            result = self.evaluate(
                f'location.origin === "https://gisogd.mos.ru" ? {expression} : null'
            )
            if result is None:
                raise AccessError("Вернись на вкладку ГИСОГД и проверь авторизацию.")
            status = result.get("status")
            if status in (401, 403) or result.get("html") or result.get("redirected"):
                raise AccessError(f"ГИСОГД вернул страницу или отказ в доступе (HTTP {status}). Проверь вход.")
            if "body" in result:
                return result["body"]
            if status == 429:
                raise AccessError("ГИСОГД ограничил частоту запросов (HTTP 429). Возобнови выгрузку позднее.")
            if attempt + 1 == attempts or (status not in (500, 502, 503, 504) and status is not None):
                raise RuntimeError(f"ГИСОГД · {result.get('network') or f'HTTP {status}'}")
            checkpoints(self.cancel, 2**(attempt + 1), 2**(attempt + 1))
