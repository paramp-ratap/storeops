import argparse
import base64
import json
import logging
import mimetypes
import os
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import detector
from query_agent import ClarificationRequired, InvalidPlan, PlannerUnavailable, QueryPlanner, run_query
from warehouse import (
    COUNTS, MEASURES, PERIODS, PRODUCTS, connection, create_job, dashboard,
    initialize, metric_catalog, next_job,
)


ROOT = Path(__file__).resolve().parent
MAX_BODY = 5_700_000
STATIC = {"/": "index.html", "/style.css": "style.css", "/app.js": "app.js",
          "/inspection-sample.png": "inspection-sample.png"}
JOB_PATH = re.compile(r"/api/ingestions/([a-f0-9]{32})")
SKU = re.compile(r"SKU-[A-Z]{2}[0-9]{2}")
IDEMPOTENCY = re.compile(r"[A-Za-z0-9._-]{1,80}")
PRIVATE_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}")
SESSION_COOKIE = "storeops_session"
SESSION_DURATION = 8 * 60 * 60
LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Session:
    store: str
    role: str

    @property
    def finance(self):
        return self.role == "finance"


def validate_records(payload):
    records = payload.get("records")
    if not isinstance(records, list) or not 1 <= len(records) <= 250:
        raise ValueError("Send between 1 and 250 records.")
    identities = set()
    for record in records:
        if not isinstance(record, dict) or set(record) != {"sku", "period", "measures"}:
            raise ValueError("Each record must contain sku, period and measures.")
        sku, period, measures = record["sku"], record["period"], record["measures"]
        if not isinstance(sku, str) or not SKU.fullmatch(sku) or period not in PERIODS:
            raise ValueError("Every record needs a valid SKU and a supported 2026 period.")
        if (period, sku) in identities:
            raise ValueError("Each SKU and period pair may appear once per job.")
        identities.add((period, sku))
        if not isinstance(measures, dict) or set(measures) != set(MEASURES):
            raise ValueError("Each record must supply every base measure.")
        for key, value in measures.items():
            if (type(value) not in (int, float) or not 0 <= value <= 1_000_000_000
                    or (key in COUNTS and value != int(value))):
                raise ValueError(f"Invalid value for {key}. Use a nonnegative bounded number.")
        if (measures["returns"] > measures["units"] or measures["promo_orders"] > measures["orders"]
                or measures["online_orders"] > measures["orders"]
                or measures["discounts"] + measures["refunds"] > measures["gross_sales"]):
            raise ValueError("Returns, order shares and deductions must fit within their source totals.")
    return records


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class DemoServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, database, tokens):
        self.database = database
        self.tokens = tokens
        self.query_planner = QueryPlanner.from_environment()
        self.sessions = {}
        self.session_lock = threading.Lock()
        self.wake_worker = threading.Event()
        self.stopping = threading.Event()
        self.model = detector.load_model() if detector.MODEL_FILE.is_file() else None
        self.inference_slot = threading.BoundedSemaphore(2)
        initialize(database)
        super().__init__(address, Handler)
        port = self.server_port
        self.browser_origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
        public_origin = os.getenv("FDE_HTTPS_ORIGIN")
        if public_origin:
            self.browser_origins.add(public_origin)
        self.worker = threading.Thread(target=self.process_jobs, name="ingestion")
        self.worker.start()

    def start_session(self, actor, previous):
        expires = time.monotonic() + SESSION_DURATION
        identifier = secrets.token_urlsafe(32)
        with self.session_lock:
            self.sessions = {key: session for key, session in self.sessions.items()
                             if session[1] > time.monotonic() and key != previous}
            self.sessions[identifier] = (actor, expires)
        return identifier

    def session_actor(self, identifier):
        with self.session_lock:
            entry = self.sessions.get(identifier)
            if entry and entry[1] > time.monotonic():
                return entry[0]
            self.sessions.pop(identifier, None)
        return None

    def end_session(self, identifier):
        with self.session_lock:
            self.sessions.pop(identifier, None)

    def process_jobs(self):
        while not self.stopping.is_set():
            try:
                if next_job(self.database):
                    continue
            except sqlite3.Error:
                LOG.exception("Ingestion worker database error")
            self.wake_worker.wait(1)
            self.wake_worker.clear()

    def server_close(self):
        self.stopping.set()
        self.wake_worker.set()
        super().server_close()
        if hasattr(self, "worker"):
            self.worker.join()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Log route templates and status only. Tokens, payloads and query strings stay out.
        path = urlsplit(self.path).path
        known = {*STATIC, "/api/health", "/api/catalog", "/api/metrics", "/api/dashboard",
                 "/api/query", "/api/ingestions", "/api/detections", "/api/session"}
        route = path if path in known else "/api/ingestions/:id" if JOB_PATH.fullmatch(path) else "-"
        LOG.info("%s %s %s", self.command, route, args[1] if len(args) > 1 else "")

    def do_GET(self):
        self.handle_request()

    def do_POST(self):
        self.handle_request()

    def do_DELETE(self):
        self.handle_request()

    def handle_request(self):
        self.session_cookie_header = None
        try:
            url = urlsplit(self.path)
            if self.command == "GET" and url.path in STATIC:
                file = ROOT / "static" / STATIC[url.path]
                if not file.is_file():
                    raise ApiError(404, "Asset is unavailable.")
                self.write(200, file.read_bytes(), mimetypes.guess_type(file.name)[0] or
                           "application/octet-stream")
                return
            status, response = self.dispatch(url.path, parse_qs(url.query, max_num_fields=12))
        except ApiError as error:
            status, response = error.status, {"error": str(error)}
        except PermissionError as error:
            status, response = 403, {"error": str(error)}
        except (ClarificationRequired, InvalidPlan, PlannerUnavailable) as error:
            status = {ClarificationRequired: 422, InvalidPlan: 502, PlannerUnavailable: 503}[type(error)]
            response = {"error": str(error)}
        except (ValueError, RecursionError) as error:
            status, response = 400, {"error": str(error) if isinstance(error, ValueError)
                                     else "JSON nesting is too deep."}
        except Exception:
            LOG.exception("API request failed")
            status, response = 500, {"error": "The request could not be completed."}
        self.write(status, json.dumps(response, allow_nan=False).encode(), "application/json")

    def write(self, status, content, content_type):
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            if self.session_cookie_header:
                self.send_header("Set-Cookie", self.session_cookie_header)
            self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' blob:; "
                             "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; style-src 'self'")
            self.end_headers()
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def session_id(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", "")).get(SESSION_COOKIE)
        except CookieError:
            return None
        return cookie.value if cookie else None

    def set_session_cookie(self, identifier, age):
        self.session_cookie_header = (
            f"{SESSION_COOKIE}={identifier}; Path=/api; Max-Age={age}; "
            "HttpOnly; Secure; SameSite=Strict"
        )

    def require_local_origin(self):
        if self.headers.get("Origin") not in self.server.browser_origins:
            raise ApiError(403, "This operation requires a same-origin browser request.")

    def session(self):
        auth = self.headers.get("Authorization")
        if auth is not None:
            scheme, _, token = auth.partition(" ")
            actor = self.server.tokens.get(token) if scheme.lower() == "bearer" else None
        else:
            actor = self.server.session_actor(self.session_id())
            if actor and self.command != "GET":
                self.require_local_origin()
        if not actor:
            raise ApiError(401, "Sign in with a valid workspace access token.")
        return actor

    def read_json(self, limit=MAX_BODY):
        if self.headers.get_content_type() != "application/json":
            raise ApiError(415, "Send application/json.")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise ApiError(400, "Invalid request length.") from error
        if length > limit:
            raise ApiError(413, "Request exceeds the upload limit.")
        if length <= 0:
            raise ApiError(400, "Send a JSON object.")
        try:
            value = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeDecodeError) as error:
            raise ApiError(400, "Could not read JSON.") from error
        if not isinstance(value, dict):
            raise ApiError(400, "Send a JSON object.")
        return value

    def dispatch(self, path, query):
        route = (self.command, path)
        if route == ("GET", "/api/health"):
            return 200, {"status": "ok", "detector_ready": self.server.model is not None}
        if route == ("POST", "/api/session"):
            self.require_local_origin()
            token = self.read_json(limit=1024).get("token")
            actor = self.server.tokens.get(token) if isinstance(token, str) else None
            if actor is None:
                raise ApiError(401, "The workspace access token was not accepted.")
            identifier = self.server.start_session(actor, self.session_id())
            self.set_session_cookie(identifier, SESSION_DURATION)
            return 200, {"signed_in": True}
        if route == ("DELETE", "/api/session"):
            self.require_local_origin()
            self.server.end_session(self.session_id())
            self.set_session_cookie("", 0)
            return 200, {"signed_in": False}
        job = JOB_PATH.fullmatch(path)
        if not path.startswith("/api/"):
            raise ApiError(404, "Route not found.")
        actor = self.session()
        database = self.server.database
        if route == ("GET", "/api/catalog"):
            with connection(database, read_only=True) as db:
                products = [dict(row) for row in db.execute("SELECT * FROM products ORDER BY sku")]
                store = db.execute("SELECT name FROM stores WHERE id=?", (actor.store,)).fetchone()
            return 200, {"products": products, "categories": list(PRODUCTS),
                         "periods": PERIODS, "store": store["name"], "role": actor.role,
                         "base_measures": list(MEASURES) if actor.finance else []}
        if route == ("GET", "/api/metrics"):
            return 200, {"metrics": metric_catalog(actor.finance)}
        if route == ("GET", "/api/dashboard"):
            period = query.get("period", [PERIODS[-1]])[0]
            metric = query.get("metric", ["net_sales" if actor.finance else "units"])[0]
            category = query.get("category", [None])[0]
            return 200, dashboard(database, actor.store, period, actor.finance, metric, category)
        if route == ("POST", "/api/query"):
            question = self.read_json().get("question")
            if not isinstance(question, str) or not 1 <= len(question.strip()) <= 240:
                raise ApiError(400, "Enter a question between 1 and 240 characters.")
            return 200, run_query(
                database, actor.store, actor.role, question, actor.finance, self.server.query_planner,
            )
        if route == ("POST", "/api/ingestions"):
            if not actor.finance:
                raise PermissionError("This workspace role cannot import financial records.")
            key = self.headers.get("Idempotency-Key", "")
            if not IDEMPOTENCY.fullmatch(key):
                raise ApiError(400, "Supply a valid Idempotency-Key header.")
            records = validate_records(self.read_json())
            try:
                job_id, created = create_job(database, actor.store, key, records)
            except ValueError as error:
                raise ApiError(409, str(error)) from error
            self.server.wake_worker.set()
            return (202 if created else 200), {"job_id": job_id, "created": created}
        if self.command == "GET" and job:
            if not actor.finance:
                raise PermissionError("This workspace role cannot view import jobs.")
            with connection(database, read_only=True) as db:
                row = db.execute("SELECT id AS job_id, status, created, finished, error FROM jobs "
                                 "WHERE id=? AND store=?", (job[1], actor.store)).fetchone()
            if not row:
                raise ApiError(404, "Import job not found.")
            result = dict(row)
            result["elapsed_ms"] = round((row["finished"] - row["created"]) * 1000, 2) \
                if row["finished"] else None
            return 200, result
        if route == ("POST", "/api/detections"):
            if self.server.model is None:
                raise ApiError(503, "The detector checkpoint is unavailable.")
            data = self.read_json().get("image")
            if not isinstance(data, str):
                raise ApiError(400, "Send a base64-encoded image.")
            try:
                raw = base64.b64decode(data, validate=True)
            except ValueError as exc:
                raise ApiError(400, "Invalid base64 image.") from exc
            if len(raw) > 4 * 1024 * 1024:
                raise ApiError(413, "Images must be under 4 MB.")
            if not self.server.inference_slot.acquire(blocking=False):
                raise ApiError(429, "Image inspection is busy. Try again shortly.")
            try:
                image = detector.open_image(raw)
                started = time.perf_counter()
                detections = detector.predict(self.server.model, image)
            finally:
                self.server.inference_slot.release()
            return 200, {"detections": detections, "width": image.width, "height": image.height,
                         "elapsed_ms": round((time.perf_counter() - started) * 1000, 2)}
        raise ApiError(404, "Route not found.")


def configured_tokens():
    accounts = {
        "FDE_CENTRAL_TOKEN": Session("central", "finance"),
        "FDE_WEST_TOKEN": Session("west", "finance"),
        "FDE_OPERATIONS_TOKEN": Session("central", "operations"),
    }
    tokens = {}
    for variable, actor in accounts.items():
        token = os.getenv(variable, "")
        if not PRIVATE_TOKEN.fullmatch(token):
            raise SystemExit(f"Set {variable} to a private token of 32–128 URL-safe characters.")
        if token in tokens:
            raise SystemExit("Workspace tokens must be unique.")
        tokens[token] = actor
    return tokens


def main():
    parser = argparse.ArgumentParser(description="Run the local store operations demo.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--database", type=Path, default=ROOT / "warehouse.sqlite3")
    options = parser.parse_args()
    public_origin = os.getenv("FDE_HTTPS_ORIGIN")
    if public_origin and not re.fullmatch(r"https://[a-z0-9][a-z0-9.-]+(?::[0-9]{1,5})?", public_origin):
        parser.error("FDE_HTTPS_ORIGIN must be a single HTTPS origin without a path.")
    if options.host != "127.0.0.1" and not public_origin:
        parser.error("A non-loopback listener requires FDE_HTTPS_ORIGIN.")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with DemoServer((options.host, options.port), options.database, configured_tokens()) as app:
        print(f"StoreOps · http://127.0.0.1:{app.server_port}", flush=True)
        try:
            app.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
