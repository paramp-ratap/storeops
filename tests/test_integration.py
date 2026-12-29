import base64
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Queue
from unittest.mock import patch

from app import DemoServer, Session, configured_tokens
from detector import MODEL_FILE, SAMPLE_FILE
from query_agent import run_query
from warehouse import COUNTS, MEASURES, metric_catalog


class ModelHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.put(request)
        reply = self.server.replies.get(timeout=2)
        body = json.dumps({"choices": [{
            "finish_reason": "stop", "message": {"content": json.dumps(reply)},
        }]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def proposed(metric, **changes):
    return {"decision": "query", "workspace": None, "metric": metric, "group": None,
            "category": None, "period": None, "rank": None, "limit": 50, **changes}


class StoreOpsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.database = Path(cls.directory.name) / "test.sqlite3"
        cls.model_server = ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler)
        cls.model_server.requests = Queue()
        cls.model_server.replies = Queue()
        cls.model_thread = threading.Thread(target=cls.model_server.serve_forever)
        cls.model_thread.start()
        with patch.dict(os.environ, {"FDE_LOCAL_MODEL": "fixture-model",
                                     "FDE_MODEL_PORT": str(cls.model_server.server_port)}):
            cls.server = DemoServer(("127.0.0.1", 0), cls.database, {
                "central": Session("central", "finance"),
                "west": Session("west", "finance"),
                "ops": Session("central", "operations"),
            })
        cls.thread = threading.Thread(target=cls.server.serve_forever)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.model_server.shutdown()
        cls.model_server.server_close()
        cls.model_thread.join()
        cls.directory.cleanup()

    def request(self, path, *, token="central", body=None, key=None, method=None,
                headers=None, include_headers=False):
        headers = dict(headers or {})
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            headers["Content-Type"] = "application/json"
        if key is not None:
            headers["Idempotency-Key"] = key
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.server.server_port}{path}",
            data=json.dumps(body).encode() if body is not None else None, headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=4) as response:
                if include_headers:
                    return response.status, json.load(response), dict(response.headers)
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            with error:
                return error.code, json.load(error)

    def ask(self, question, plan, **options):
        self.model_server.replies.put(plan)
        result = self.request("/api/query", body={"question": question}, **options)
        model_request = self.model_server.requests.get_nowait()
        self.assertEqual(model_request["model"], "fixture-model")
        self.assertEqual(model_request["response_format"]["type"], "json_schema")
        self.assertEqual(model_request["messages"][-1], {"role": "user", "content": question})
        return result

    def test_private_credentials_and_browser_sessions(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(SystemExit):
                configured_tokens()
        with patch.dict(os.environ, {"FDE_CENTRAL_TOKEN": "demo-finance-central"}):
            with self.assertRaises(SystemExit):
                configured_tokens()

        origin = {"Origin": f"http://127.0.0.1:{self.server.server_port}"}
        status, _ = self.request("/api/session", token=None, body={"token": "demo-finance-central"},
                                 headers=origin)
        self.assertEqual(status, 401)
        self.assertEqual(self.request("/api/session", token=None, body={"token": "ops"})[0], 403)
        status, body, headers = self.request("/api/session", token=None, body={"token": "ops"},
                                             headers=origin, include_headers=True)
        self.assertEqual((status, body), (200, {"signed_in": True}))
        session = headers["Set-Cookie"]
        for flag in ("HttpOnly", "Secure", "SameSite=Strict"):
            self.assertIn(flag, session)
        cookie = {"Cookie": session.split(";")[0]}
        self.assertEqual(self.request("/api/catalog", token=None, headers=cookie)[1]["role"], "operations")
        self.assertEqual(self.ask("net sales", proposed("net_sales"), token=None,
                                  headers={**cookie, **origin})[0], 403)
        self.assertEqual(self.ask("units", proposed("units"), token=None,
                                  headers={**cookie, **origin})[0], 200)
        self.assertEqual(self.request("/api/query", token=None, headers=cookie,
                                      body={"question": "units"})[0], 403)
        self.assertEqual(self.request("/api/session", token=None, method="DELETE",
                                      headers={**cookie, **origin})[0], 200)
        self.assertEqual(self.request("/api/catalog", token=None, headers=cookie)[0], 401)

    def test_dashboard_and_access(self):
        self.assertEqual(self.request("/api/health", token=None)[0], 200)
        self.assertEqual(self.request("/api/catalog", token=None)[0], 401)
        status, catalog = self.request("/api/catalog")
        self.assertEqual(status, 200)
        self.assertEqual(len(catalog["products"]), 24)
        self.assertGreaterEqual(len(self.request("/api/metrics")[1]["metrics"]), 50)
        status, dashboard = self.request("/api/dashboard?period=2026-12")
        self.assertEqual(status, 200)
        self.assertEqual(len(dashboard["trend"]), 12)
        self.assertEqual(len(dashboard["skus"]), 24)
        self.assertNotEqual(dashboard["summary"], self.request("/api/dashboard", token="west")[1]["summary"])
        self.assertEqual(self.request("/api/dashboard?metric=net_sales", token="ops")[0], 400)
        self.assertEqual(self.request("/api/dashboard?category=Pizza")[1]["skus"][0]["category"], "Pizza")

    def test_query_guardrails_and_metric_coverage(self):
        status, response = self.ask(
            "Which five items made us the most money in December?",
            proposed("operating_profit", group="sku", period="2026-12", rank="top", limit=5),
        )
        self.assertEqual(status, 200, response)
        self.assertEqual(len(response["rows"]), 5)
        self.assertEqual(response["parameters"]["store"], "central")
        self.assertIn(":store", response["sql"])
        self.assertEqual(response["model"], "fixture-model")
        result = self.ask("Net sales by month", proposed("net_sales", group="month"), token="west")
        self.assertEqual(result[1]["parameters"]["store"], "west")
        self.assertEqual(self.ask("net sales", proposed("net_sales"), token="ops")[0], 403)
        self.assertEqual(self.ask("Central Kitchen sales", proposed("net_sales"), token="west")[0], 403)
        self.assertEqual(self.ask("Compare store sales", proposed("net_sales", workspace="other"),
                                  token="west")[0], 403)
        self.assertEqual(self.ask("What should we investigate?", proposed(None, decision="clarify"))[0],
                         422)
        self.assertEqual(self.ask("What will our sales be in 2035?",
                                  proposed("net_sales", period="2026-01"))[0], 422)
        for plan in (proposed("units", limit=99), proposed("net_sales", store="central"),
                     proposed("raw_sql"), "SELECT * FROM facts"):
            self.assertEqual(self.ask("example question", plan)[0], 502)
        for finance in (False, True):
            for definition in metric_catalog(finance):
                key = definition["key"]
                expected = self.request(f"/api/dashboard?metric={key}&period=2026-12",
                                        token="central" if finance else "ops")[1]["trend"][-1]["value"]
                self.model_server.replies.put(proposed(key, period="2026-12"))
                result = run_query(self.database, "central", "finance" if finance else "operations",
                                   key, finance, self.server.query_planner)
                self.model_server.requests.get_nowait()
                self.assertEqual(result["rows"][0]["value"], expected, key)
        with closing(sqlite3.connect(self.database)) as db:
            outcomes = db.execute("SELECT DISTINCT outcome FROM query_audit").fetchall()
        self.assertEqual({outcome for (outcome,) in outcomes}, {"success", "rejected"})

    def test_model_is_required_even_for_a_standard_question(self):
        with patch.object(self.server, "query_planner", None):
            status, result = self.request("/api/query", body={"question": "net sales by month"})
        self.assertEqual(status, 503)
        self.assertIn("AI planner is not configured", result["error"])

    def wait_for_job(self, job_id):
        for _ in range(40):
            status, job = self.request(f"/api/ingestions/{job_id}")
            self.assertEqual(status, 200)
            if job["status"] != "queued":
                return job
            time.sleep(.04)
        self.fail("Ingestion worker did not finish.")

    def test_import_upsert_idempotency_and_rollback(self):
        measures = {key: 10 if key in COUNTS else 0 for key in MEASURES}
        measures["gross_sales"] = 1234
        record = {"sku": "SKU-PI01", "period": "2026-01", "measures": measures}
        body = {"records": [record]}
        status, queued = self.request("/api/ingestions", body=body, key="same")
        self.assertEqual(status, 202)
        job = queued["job_id"]
        self.assertEqual(self.wait_for_job(job)["status"], "complete")
        self.assertEqual(self.request("/api/ingestions", body=body, key="same"),
                         (200, {"job_id": job, "created": False}))
        self.assertEqual(self.request(f"/api/ingestions/{job}", token="west")[0], 404)
        self.assertEqual(self.request("/api/ingestions", body=body, key="ops", token="ops")[0], 403)
        changed = {**record, "measures": {**measures, "gross_sales": 2500}}
        self.assertEqual(self.request("/api/ingestions", body={"records": [changed]}, key="same")[0], 409)
        status, failed = self.request("/api/ingestions", body={
            "records": [changed, {**record, "sku": "SKU-PI99"}],
        }, key="atomic")
        self.assertEqual(status, 202)
        self.assertEqual(self.wait_for_job(failed["job_id"])["status"], "failed")
        with closing(sqlite3.connect(self.database)) as db:
            saved = db.execute("SELECT gross_sales FROM facts WHERE store='central' AND sku=? AND period=?",
                               (record["sku"], record["period"])).fetchone()[0]
        self.assertEqual(saved, 1234)

    @unittest.skipUnless(MODEL_FILE.is_file() and SAMPLE_FILE.is_file(), "train detector first")
    def test_sample_detection(self):
        encoded = base64.b64encode(SAMPLE_FILE.read_bytes()).decode()
        status, result = self.request("/api/detections", body={"image": encoded})
        self.assertEqual(status, 200, result)
        self.assertEqual((result["width"], result["height"]), (384, 384))
        self.assertEqual({row["label"] for row in result["detections"]}, {"Pepperoni", "Mushroom"})
        self.assertTrue(all(0 <= coordinate <= 1 for entry in result["detections"] for coordinate in entry["box"]))
        self.assertEqual(self.request("/api/detections", body={"image": "bad!"})[0], 400)


if __name__ == "__main__":
    unittest.main()
