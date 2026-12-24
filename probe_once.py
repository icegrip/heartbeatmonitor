"""Одноразовый запуск точки проверки — для GitHub Actions и cron.

Забирает свои задания, выполняет, отправляет результаты и выходит.
В отличие от probe_agent.py не крутится в цикле.

Переменные окружения:
    PROBE_CODE   — код точки (например gh)
    PROBE_TOKEN  — токен агента
    SERVER_URL   — по умолчанию https://heartbeatmonitor.com.ru
"""

import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.request

SERVER_URL = os.getenv("SERVER_URL", "https://heartbeatmonitor.com.ru").rstrip("/")
PROBE_CODE = os.getenv("PROBE_CODE", "gh")
PROBE_TOKEN = os.getenv("PROBE_TOKEN", "")
MAX_SCAN = 200_000


def _http(url, method="GET", timeout=10):
    req = urllib.request.Request(url, method=method.upper())
    req.add_header("User-Agent", f"HeartbeatMonitor-Probe/{PROBE_CODE}")
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return resp.status, resp.read(MAX_SCAN)


def _match(text, pattern, is_regex):
    if not pattern:
        return True
    if not is_regex:
        return pattern in text
    try:
        return re.search(pattern, text[:MAX_SCAN]) is not None
    except re.error:
        return False



def _json_path_value(text, path):
    import json as _json
    try:
        data = _json.loads(text)
    except Exception as e:
        return None, f"ответ не JSON: {str(e)[:80]}"
    cur = data
    for part in [p for p in str(path).replace("[", ".").replace("]", "").split(".") if p != ""]:
        if isinstance(cur, dict):
            if part not in cur:
                return None, f"в JSON нет поля «{path}»"
            cur = cur[part]
        elif isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return None, f"в JSON нет элемента «{path}»"
        else:
            return None, f"в JSON нет поля «{path}»"
    return cur, None


def _json_ok(value, expected):
    if expected is None or expected == "":
        return value is not None
    exp = str(expected).strip().lower()
    if isinstance(value, bool):
        return ("true" if value else "false") == exp or str(value).lower() == exp
    if value is None:
        return False
    return str(value).strip().lower() == exp


def run_check(item):
    started = time.monotonic()
    status_code = None
    error = None
    ok = False
    try:
        status_code, raw = _http(item["url"], item.get("method", "GET"),
                                 timeout=int(item.get("timeout_seconds") or 10))
        body = raw.decode("utf-8", "replace")
        body_ok = _match(body, item.get("body_contains") or "",
                         bool(item.get("body_contains_is_regex")))
        json_path = item.get("json_path")
        if json_path:
            val, why = _json_path_value(body, json_path)
            if why:
                body_ok = False
                error = why
            elif not _json_ok(val, item.get("json_expected")):
                body_ok = False
                error = f"поле «{json_path}» = {val!r}, ожидалось {item.get('json_expected')!r}"
        expected = int(item.get("expected_status") or 200)
        ok = status_code == expected and body_ok
        if not ok and status_code != expected:
            error = f"ожидался {expected}, получен {status_code}"
        elif not ok and not error:
            error = "в ответе нет ожидаемого текста"
    except urllib.error.HTTPError as e:
        status_code = e.code
        error = f"HTTP {e.code}"
    except Exception as e:
        error = str(e)[:300]

    return {
        "check_uuid": item["uuid"],
        "ok": ok,
        "status_code": status_code,
        "response_ms": int((time.monotonic() - started) * 1000),
        "error": error if not ok else None,
    }


def call(path, method="GET", payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(SERVER_URL + path, data=data, method=method)
    req.add_header("X-Probe-Code", PROBE_CODE)
    req.add_header("X-Probe-Token", PROBE_TOKEN)
    req.add_header("Content-Type", "application/json")
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=30, context=ctx) as resp:
        return json.loads(resp.read())


def main():
    if not PROBE_TOKEN:
        print("PROBE_TOKEN не задан", file=sys.stderr)
        return 1

    data = call("/internal/probes/assignments")
    checks = data.get("checks", [])
    if not checks:
        print("заданий нет")
        return 0

    results = [run_check(c) for c in checks]
    resp = call(f"/internal/probes/{PROBE_CODE}/results",
                method="POST", payload={"results": results})
    print(f"отправлено {resp.get('saved', 0)} из {len(checks)}")

    for r in results:
        mark = "OK " if r["ok"] else "ERR"
        print(f"  {mark} {r['status_code']} {r['response_ms']}мс {r['error'] or ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
