"""Hämtar data från Garmin Connect Personal API och Google Health API.

Bara Pythons standardbibliotek används, så inget behöver installeras.
"""
import base64
import hashlib
import http.server
import json
import os
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import date, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
TOKENS_FILE = os.path.join(HERE, "tokens.json")


# --------------------------------------------------------------------------- #
# Gemensamt
# --------------------------------------------------------------------------- #
def _load_tokens():
    if os.path.exists(TOKENS_FILE):
        with open(TOKENS_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {}


def _save_tokens(tokens):
    with open(TOKENS_FILE, "w", encoding="utf-8") as f:
        json.dump(tokens, f, indent=2)
    try:
        os.chmod(TOKENS_FILE, 0o600)
    except OSError:
        pass


def _http(method, url, headers=None, data=None, raw=False, retries=3):
    body = None
    if data is not None:
        if isinstance(data, (dict, list)) and not isinstance(data, bytes):
            if headers and headers.get("Content-Type") == "application/x-www-form-urlencoded":
                body = urllib.parse.urlencode(data).encode()
            else:
                body = json.dumps(data).encode()
                headers = {**(headers or {}), "Content-Type": "application/json"}
        else:
            body = data
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                content = r.read()
                if raw:
                    return content
                if not content:
                    return None
                try:
                    return json.loads(content)
                except ValueError:
                    text = content.decode("utf-8", errors="replace").strip()
                    if text.startswith("<"):
                        raise RuntimeError(f"Fick en webbsida i stället för data från {url.split('?')[0]} "
                                           f"(HTTP {r.status}): {text[:200]}")
                    return text  # t.ex. en token i ren text
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < retries - 1:
                wait = int(e.headers.get("Retry-After", "10"))
                print(f"  ... för många anrop, väntar {wait} s")
                time.sleep(wait)
                continue
            msg = e.read().decode(errors="replace")[:400]
            raise RuntimeError(f"HTTP {e.code} från {url.split('?')[0]}: {msg}") from None
    raise RuntimeError("Gav upp efter flera försök")


def date_chunks(start, end, days):
    """Delar upp [start, end] i bitar om högst `days` dagar."""
    cur = start
    while cur <= end:
        stop = min(cur + timedelta(days=days - 1), end)
        yield cur, stop
        cur = stop + timedelta(days=1)


# --------------------------------------------------------------------------- #
# Garmin Connect Personal API
# https://developer.garmin.com/gc-developer-program/personal/personal-api/
# --------------------------------------------------------------------------- #
class Garmin:
    BASE = "https://personal.connectapi.garmin.com"
    TOKEN_URL = BASE + "/personalapitoken-service/personal-api/personal-api-key/token"

    def __init__(self, api_key):
        self.api_key = api_key
        self.token = None

    def _get_token(self):
        tokens = _load_tokens().get("garmin", {})
        if tokens.get("access_token") and tokens.get("expires_at", 0) > time.time() + 60:
            return tokens["access_token"]
        resp = _http("POST", self.TOKEN_URL, headers={"Authorization": f"ApiKey {self.api_key}"})
        # Svarsformatet är inte dokumenterat i detalj; vi tar de vanligaste fältnamnen.
        if isinstance(resp, str):
            access, expires_in = resp.strip().strip('"'), 3600
        else:
            access = (resp.get("access_token") or resp.get("accessToken")
                      or resp.get("token") or resp.get("personalApiToken"))
            expires_in = resp.get("expires_in") or resp.get("expiresIn") or 3600
        if not access:
            raise RuntimeError(f"Kunde inte läsa Garmin-token ur svaret: {str(resp)[:300]}")
        all_tokens = _load_tokens()
        all_tokens["garmin"] = {"access_token": access, "expires_at": time.time() + int(expires_in)}
        _save_tokens(all_tokens)
        return access

    def get(self, path, params=None, raw=False):
        if not self.token:
            self.token = self._get_token()
        url = self.BASE + path
        if params:
            url += "?" + urllib.parse.urlencode(params, doseq=True)
        return _http("GET", url, headers={"Authorization": f"Bearer {self.token}",
                                          "Accept": "application/json"}, raw=raw)

    # --- data ---
    def activities(self, start, end):
        out, offset = [], 0
        while True:
            page = self.get("/activitylist-service/activities/search/activities", {
                "start": offset, "limit": 99, "startDate": start.isoformat(),
                "endDate": end.isoformat(), "sortOrder": "asc"}) or []
            out += page
            if len(page) < 99:
                return out
            offset += 99

    def daily_summaries(self, start, end):
        out = []
        for a, b in date_chunks(start, end, 365):
            resp = self.get("/usersummary-service/v2/dailysummaries",
                            {"startDate": a.isoformat(), "endDate": b.isoformat()}) or {}
            out += resp.get("data", []) if isinstance(resp, dict) else resp
        return out

    def sleep(self, start, end):
        out = []
        for a, b in date_chunks(start, end, 31):
            out += self.get("/sleep-service/sleep/dailySleepSummariesByDate",
                            {"startDate": a.isoformat(), "endDate": b.isoformat()}) or []
        return out

    def hrv(self, start, end):
        out = []
        for a, b in date_chunks(start, end, 31):
            try:
                resp = self.get(f"/hrv-service/hrv/daily/{a.isoformat()}/{b.isoformat()}") or {}
            except RuntimeError:
                continue  # Forerunner 245 mäter inte HRV-status – helt normalt
            out += resp.get("hrvSummaries", []) or []
        return out

    def vo2max(self, start, end):
        out = []
        for a, b in date_chunks(start, end, 31):
            out += self.get(f"/metrics-service/metrics/maxmet/daily/{a.isoformat()}/{b.isoformat()}") or []
        return out

    def download_activity(self, activity_id):
        """Originalfilen (.FIT i en zip)."""
        return self.get(f"/download-service/files/activity/{activity_id}", raw=True)


# --------------------------------------------------------------------------- #
# Google Health API (ersätter Fitbit Web API) – för Fitbit Air
# https://developers.google.com/health
# --------------------------------------------------------------------------- #
class GoogleHealth:
    BASE = "https://health.googleapis.com/v4/users/me/dataTypes"
    AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
    TOKEN_URL = "https://oauth2.googleapis.com/token"
    SCOPES = [
        "https://www.googleapis.com/auth/googlehealth.sleep.readonly",
        "https://www.googleapis.com/auth/googlehealth.health_metrics_and_measurements.readonly",
        "https://www.googleapis.com/auth/googlehealth.activity_and_fitness.readonly",
    ]

    def __init__(self, client_id, client_secret):
        self.client_id = client_id
        self.client_secret = client_secret
        self.token = None

    # --- OAuth (installerad app med loopback-redirect + PKCE) ---
    def login(self):
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        state = secrets.token_urlsafe(16)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        redirect = f"http://127.0.0.1:{port}"
        result = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                result.update({k: v[0] for k, v in q.items()})
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write("<h2>Klart! Du kan stänga fliken och gå tillbaka till terminalen.</h2>".encode())

            def log_message(self, *a):
                pass

        server = http.server.HTTPServer(("127.0.0.1", port), Handler)
        t = threading.Thread(target=server.handle_request, daemon=True)
        t.start()
        url = self.AUTH_URL + "?" + urllib.parse.urlencode({
            "client_id": self.client_id, "redirect_uri": redirect, "response_type": "code",
            "scope": " ".join(self.SCOPES), "access_type": "offline", "prompt": "select_account consent",
            "code_challenge": challenge, "code_challenge_method": "S256", "state": state})
        print("Öppnar Google-inloggning i webbläsaren. Om inget händer, öppna:\n" + url)
        webbrowser.open(url)
        print("Väntar på inloggningen... (avbryt med Ctrl+C)")
        try:
            for _ in range(300):  # korta väntetider så att Ctrl+C fungerar även på Windows
                t.join(timeout=1)
                if not t.is_alive():
                    break
        except KeyboardInterrupt:
            print("\nAvbrutet.")
            server.server_close()
            raise SystemExit(1)
        server.server_close()
        if result.get("state") != state or "code" not in result:
            raise RuntimeError(f"Inloggningen avbröts: {result.get('error', 'ingen kod mottogs')}")
        tok = _http("POST", self.TOKEN_URL, headers={"Content-Type": "application/x-www-form-urlencoded"},
                    data={"code": result["code"], "client_id": self.client_id,
                          "client_secret": self.client_secret, "redirect_uri": redirect,
                          "grant_type": "authorization_code", "code_verifier": verifier})
        self._store(tok)
        print("Inloggad mot Google Health.")

    def _store(self, tok):
        all_tokens = _load_tokens()
        old = all_tokens.get("google", {})
        all_tokens["google"] = {
            "access_token": tok["access_token"],
            "refresh_token": tok.get("refresh_token", old.get("refresh_token")),
            "expires_at": time.time() + int(tok.get("expires_in", 3600)),
        }
        _save_tokens(all_tokens)
        self.token = tok["access_token"]

    def _access_token(self):
        g = _load_tokens().get("google")
        if not g:
            raise RuntimeError("Inte inloggad mot Google Health. Kör:  python app.py login-google")
        if g["expires_at"] > time.time() + 60:
            return g["access_token"]
        try:
            tok = _http("POST", self.TOKEN_URL, headers={"Content-Type": "application/x-www-form-urlencoded"},
                        data={"refresh_token": g["refresh_token"], "client_id": self.client_id,
                              "client_secret": self.client_secret, "grant_type": "refresh_token"})
        except RuntimeError as e:
            raise RuntimeError("Google-inloggningen har gått ut (appar i testläge loggas ut efter ca 7 dagar). "
                               "Kör:  python app.py login-google") from e
        self._store(tok)
        return tok["access_token"]

    def _list(self, data_type, filt, page_size=None, method="dataPoints"):
        token = self.token or self._access_token()
        self.token = token
        out, page = [], None
        while True:
            params = {"filter": filt}
            if page_size:
                params["pageSize"] = page_size
            if page:
                params["pageToken"] = page
            url = f"{self.BASE}/{data_type}/{method}?" + urllib.parse.urlencode(params)
            resp = _http("GET", url, headers={"Authorization": f"Bearer {token}"}) or {}
            out += resp.get("dataPoints", [])
            page = resp.get("nextPageToken")
            if not page:
                return out

    # --- data ---
    def daily_hrv(self, start, end):
        f = f'daily_heart_rate_variability.date >= "{start}" AND daily_heart_rate_variability.date < "{end + timedelta(days=1)}"'
        return self._list("daily-heart-rate-variability", f, 1000)

    def daily_resting_hr(self, start, end):
        f = f'daily_resting_heart_rate.date >= "{start}" AND daily_resting_heart_rate.date < "{end + timedelta(days=1)}"'
        return self._list("daily-resting-heart-rate", f, 1000)

    def daily_respiratory_rate(self, start, end):
        f = f'daily_respiratory_rate.date >= "{start}" AND daily_respiratory_rate.date < "{end + timedelta(days=1)}"'
        return self._list("daily-respiratory-rate", f, 1000)

    def sleep_temperature(self, start, end):
        f = f'daily_sleep_temperature_derivations.date >= "{start}" AND daily_sleep_temperature_derivations.date < "{end + timedelta(days=1)}"'
        return self._list("daily-sleep-temperature-derivations", f, 1000)

    def heart_rate(self, start_iso, end_iso):
        """Pulsmätningar mellan två tidpunkter (RFC 3339, UTC)."""
        f = f'heart_rate.sample_time.physical_time >= "{start_iso}" AND heart_rate.sample_time.physical_time < "{end_iso}"'
        return self._list("heart-rate", f, 10000)

    def sleep(self, start, end):
        f = f'sleep.interval.civil_end_time >= "{start}" AND sleep.interval.civil_end_time < "{end + timedelta(days=1)}"'
        return self._list("sleep", f, 25)
