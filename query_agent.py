import json
import os
import re
import sqlite3
import time
import urllib.request
from dataclasses import dataclass

from warehouse import MEASURES, METRICS, OPS_METRICS, PERIODS, PRODUCTS, connection


ALIASES = {key.replace("_", " "): key for key in METRICS}
ALIASES.update({
    "revenue": "net_sales", "sales": "net_sales", "profit": "operating_profit",
    "margin": "gross_margin", "units sold": "units", "order count": "orders",
    "cost of goods sold": "cogs", "aov": "average_order_value", "total revenue": "net_sales",
})
QUESTION = re.compile(
    r"(?:(?:show me|show|what (?:is|was|are|were)|give me|calculate|list) )?"
    r"(?:the )?(?:(?P<rank>top|bottom) (?P<limit>[0-9]{1,2}) (?P<rank_group>skus|categories) by )?"
    r"(?P<metric>[a-z ]+?)"
    r"(?: by (?P<group>month|category|sku))?"
    r"(?: (?:for|in) (?P<category>pizza|sides|drinks|desserts))?"
    r"(?: (?:for|in|during) (?P<period>2026-(?:0[1-9]|1[0-2])))?"
)
GROUPS = {
    "month": ("period", "period ASC"),
    "category": ("category", "value DESC, category ASC"),
    "sku": ("sku, name", "value DESC, sku ASC"),
}
OPS_COLUMNS = set(MEASURES) & OPS_METRICS | {"units", "returns", "orders", "inventory_units"}


@dataclass(frozen=True)
class Plan:
    metric: str
    group: str | None
    category: str | None
    period: str | None
    rank: str | None
    limit: int


def interpret(question, finance):
    question = re.sub(r"\s+", " ", question.lower().strip().removesuffix("?")).strip()
    match = QUESTION.fullmatch(question)
    if not match:
        raise ValueError("Try “net sales by month” or “top 5 SKUs by units for Pizza in 2026-12”.")
    parts = match.groupdict()
    phrase = parts["metric"]
    metric = ALIASES.get(phrase) or ALIASES.get(phrase.removeprefix("total "))
    if metric is None:
        raise ValueError(f"Unknown metric “{parts['metric']}”. Choose a metric from the catalog.")
    if not finance and metric not in OPS_METRICS:
        raise PermissionError("This workspace role cannot query that metric.")
    group = parts["group"]
    if parts["rank"]:
        if group:
            raise ValueError("Specify one grouping for a ranked query.")
        group = "sku" if parts["rank_group"] == "skus" else "category"
    limit = int(parts["limit"] or 50)
    if not 1 <= limit <= 50:
        raise ValueError("Choose a row limit from 1 to 50.")
    category = next((name for name in PRODUCTS if name.lower() == parts["category"]), None)
    return Plan(metric, group, category, parts["period"], parts["rank"], limit)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def interpret_with_model(question, finance, model):
    allowed = set(METRICS) if finance else OPS_METRICS
    instructions = (
        "Translate the user question into exactly one JSON object or null for unsupported questions. "
        "Do not emit SQL. The keys are metric, group, category, period, rank, limit. "
        f"Metric is one of {sorted(allowed)}. "
        f"Group is null or one of {list(GROUPS)}. Category is null or one of {list(PRODUCTS)}. "
        f"Period is null or one of {PERIODS}. Rank is null, top, or bottom. "
        "Ranking requires sku or category grouping. Limit is an integer from 1 to 50. "
        "Only answer questions representable in these fields. Never discard unsupported filters."
    )
    port = int(os.getenv("FDE_MODEL_PORT", "11434"))
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/chat/completions",
        data=json.dumps({"model": model, "temperature": 0, "max_tokens": 250, "messages": [
            {"role": "system", "content": instructions}, {"role": "user", "content": question},
        ]}).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer local"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=12) as response:
            result = json.loads(response.read(32_769))
        payload = json.loads(result["choices"][0]["message"]["content"])
    except (OSError, KeyError, IndexError, TypeError, ValueError) as error:
        raise ValueError("The local model could not produce a valid query plan.") from error
    required = {"metric", "group", "category", "period", "rank", "limit"}
    if not isinstance(payload, dict) or set(payload) != required:
        raise ValueError("The local model could not interpret that question.")
    for key, choices in (
        ("metric", list(allowed)), ("group", [None, *GROUPS]), ("category", [None, *PRODUCTS]),
        ("period", [None, *PERIODS]), ("rank", [None, "top", "bottom"]),
    ):
        if payload[key] not in choices:
            raise ValueError("The local model selected an unsupported query field.")
    if (type(payload["limit"]) is not int or not 1 <= payload["limit"] <= 50
            or (payload["rank"] and payload["group"] not in ("category", "sku"))):
        raise ValueError("The local model selected an unsupported ranking or limit.")
    return Plan(**payload)


def compile_plan(plan, store):
    params = {"store": store, "row_limit": plan.limit}
    filters = ["store = :store"]
    if plan.period:
        filters.append("period = :period")
        params["period"] = plan.period
    if plan.category:
        filters.append("category = :category")
        params["category"] = plan.category
    group_columns, order = GROUPS.get(plan.group, ("", ""))
    if plan.rank == "bottom":
        order = order.replace("value DESC", "value ASC")
    columns = f"{group_columns}, " if group_columns else ""
    sql = (f"SELECT {columns}ROUND({METRICS[plan.metric]}, 2) AS value\n"
           "FROM facts JOIN products USING (sku)\n"
           f"WHERE {' AND '.join(filters)}\n")
    if group_columns:
        sql += f"GROUP BY {group_columns}\n"
    if order:
        sql += f"ORDER BY {order}\n"
    return sql + "LIMIT :row_limit", params


def run_query(path, store, role, question, finance):
    started = time.perf_counter()
    template = "unrecognized"
    outcome = "rejected"
    try:
        try:
            plan = interpret(question, finance)
        except ValueError:
            model = os.getenv("FDE_LOCAL_MODEL")
            if not model:
                raise
            plan = interpret_with_model(question, finance, model)
        template = f"{plan.metric}/{plan.group or 'total'}"
        sql, params = compile_plan(plan, store)
        deadline = time.monotonic() + 0.5
        allowed = {"store", "period", "sku"} | (set(MEASURES) if finance else OPS_COLUMNS)

        def authorize(action, arg1, arg2, schema, trigger):
            if action == sqlite3.SQLITE_SELECT:
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_FUNCTION and arg2 in {"sum", "round", "nullif"}:
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_READ and schema == "main":
                if ((arg1 == "facts" and arg2 in allowed) or
                        (arg1 == "products" and arg2 in {"sku", "name", "category"})):
                    return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        with connection(path, read_only=True) as db:
            db.set_authorizer(authorize)
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 250)
            cursor = db.execute(sql, params)
            columns = [entry[0] for entry in cursor.description]
            rows = [dict(row) for row in cursor.fetchall()]
        outcome = "success"
        return {"sql": sql, "parameters": params, "columns": columns, "rows": rows,
                "metric": plan.metric, "elapsed_ms": round((time.perf_counter() - started) * 1000, 2)}
    finally:
        elapsed = (time.perf_counter() - started) * 1000
        with connection(path) as db:
            db.execute("INSERT INTO query_audit VALUES (?, ?, ?, ?, ?, ?)",
                       (store, role, template, outcome, elapsed, time.time()))
