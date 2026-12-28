import calendar
import json
import random
import sqlite3
import time
import uuid
from contextlib import contextmanager


PRODUCTS = {
    "Pizza": ["Classic Margherita", "Smoky Pepperoni", "Garden Supreme", "Farmhouse",
              "BBQ Chicken", "Four Cheese", "Spicy Paneer", "Double Mushroom"],
    "Sides": ["Garlic Bread", "Cheesy Sticks", "Potato Wedges", "Chicken Wings",
              "Jalapeño Bites", "Stuffed Garlic Bread"],
    "Drinks": ["Cola", "Lemon Soda", "Orange Fizz", "Sparkling Water", "Iced Tea"],
    "Desserts": ["Chocolate Lava Cake", "Cinnamon Bites", "Brownie", "Vanilla Cup",
                 "Cookie Dough"],
}

# Currency columns store INR and are rounded at query/output boundaries.
MEASURES = (
    "units", "orders", "returns", "gross_sales", "discounts", "refunds", "tax",
    "ingredient_cost", "packaging_cost", "labor_cost", "delivery_cost", "platform_fee",
    "marketing_cost", "waste_cost", "inventory_cost", "rent_allocation", "utilities",
    "payment_fee", "royalty", "support_cost", "promo_orders", "online_orders",
    "stockout_hours", "inventory_units",
)
SUMS = {key: f"SUM({key})" for key in MEASURES}
NET = "(gross_sales - discounts - refunds)"
COGS = "(ingredient_cost + packaging_cost)"
FULFILLMENT = "(labor_cost + delivery_cost + platform_fee + payment_fee)"
OVERHEAD = "(marketing_cost + waste_cost + inventory_cost + rent_allocation + utilities + royalty + support_cost)"
CONTRIBUTION = f"({NET} - {COGS} - {FULFILLMENT})"
PROFIT = f"({CONTRIBUTION} - {OVERHEAD})"


def ratio(numerator, denominator, multiplier=1):
    return f"(1.0 * SUM({numerator}) * {multiplier} / NULLIF(SUM({denominator}), 0))"


DERIVED = {
    "net_sales": f"SUM({NET})",
    "cogs": f"SUM({COGS})",
    "gross_profit": f"SUM({NET} - {COGS})",
    "gross_margin": ratio(f"{NET} - {COGS}", NET, 100),
    "fulfillment_cost": f"SUM({FULFILLMENT})",
    "overhead_cost": f"SUM({OVERHEAD})",
    "contribution_profit": f"SUM({CONTRIBUTION})",
    "contribution_margin": ratio(CONTRIBUTION, NET, 100),
    "operating_profit": f"SUM({PROFIT})",
    "operating_margin": ratio(PROFIT, NET, 100),
    "total_cost": f"SUM({COGS} + {FULFILLMENT} + {OVERHEAD})",
    "collected_sales": f"SUM({NET} + tax)",
    "average_order_value": ratio(NET, "orders"),
    "average_unit_price": ratio(NET, "units"),
    "gross_unit_price": ratio("gross_sales", "units"),
    "units_per_order": ratio("units", "orders"),
    "cost_per_unit": ratio(f"{COGS} + {FULFILLMENT} + {OVERHEAD}", "units"),
    "cogs_per_unit": ratio(COGS, "units"),
    "labor_per_order": ratio("labor_cost", "orders"),
    "delivery_per_order": ratio("delivery_cost", "orders"),
    "discount_rate": ratio("discounts", "gross_sales", 100),
    "refund_rate": ratio("refunds", "gross_sales", 100),
    "return_rate": ratio("returns", "units", 100),
    "tax_rate": ratio("tax", NET, 100),
    "promo_order_share": ratio("promo_orders", "orders", 100),
    "online_order_share": ratio("online_orders", "orders", 100),
    "marketing_rate": ratio("marketing_cost", NET, 100),
    "waste_rate": ratio("waste_cost", NET, 100),
    "royalty_rate": ratio("royalty", NET, 100),
    "delivery_rate": ratio("delivery_cost", NET, 100),
    "sell_through": ratio("units", "units + inventory_units", 100),
    "profit_per_order": ratio(PROFIT, "orders"),
}

METRICS = {**SUMS, **DERIVED}
COUNTS = {"units", "orders", "returns", "promo_orders", "online_orders", "inventory_units"}
OPS_METRICS = COUNTS | {"stockout_hours", "units_per_order", "return_rate",
                        "promo_order_share", "online_order_share", "sell_through"}
PERIODS = [f"2026-{month:02}" for month in range(1, 13)]
INSERT = f"""INSERT INTO facts (store, period, sku, {', '.join(MEASURES)})
VALUES ({', '.join('?' for _ in range(3 + len(MEASURES)))})
ON CONFLICT (store, period, sku) DO UPDATE SET
{', '.join(f'{name}=excluded.{name}' for name in MEASURES)}"""


def metric_catalog(finance):
    return [
        {
            "key": key,
            "label": key.replace("_", " ").capitalize().replace("Cogs", "COGS"),
            "unit": ("count" if key in COUNTS else "hours" if key == "stockout_hours"
                     else "number" if key == "units_per_order" else "percent"
                     if key.endswith(("_rate", "_margin", "_share")) or key == "sell_through"
                     else "INR"),
        }
        for key in METRICS if finance or key in OPS_METRICS
    ]


@contextmanager
def connection(path, *, read_only=False):
    if read_only:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    else:
        db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    try:
        with db:
            yield db
    finally:
        db.close()


def initialize(path):
    with connection(path) as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(f"""
            CREATE TABLE IF NOT EXISTS stores (
                id TEXT PRIMARY KEY, name TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS products (
                sku TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS facts (
                store TEXT NOT NULL REFERENCES stores(id), period TEXT NOT NULL,
                sku TEXT NOT NULL REFERENCES products(sku),
                {', '.join(f'{name} REAL NOT NULL CHECK ({name} >= 0)' for name in MEASURES)},
                PRIMARY KEY (store, period, sku)
            );
            CREATE INDEX IF NOT EXISTS facts_store_sku_period ON facts(store, sku, period);
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, store TEXT NOT NULL REFERENCES stores(id),
                idempotency_key TEXT NOT NULL, status TEXT NOT NULL,
                payload TEXT NOT NULL, created REAL NOT NULL, finished REAL,
                error TEXT, UNIQUE (store, idempotency_key)
            );
            CREATE TABLE IF NOT EXISTS query_audit (
                store TEXT NOT NULL, role TEXT NOT NULL, template TEXT NOT NULL,
                outcome TEXT NOT NULL, elapsed_ms REAL NOT NULL, created REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS jobs_pending ON jobs(status, created);
        """)
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM products LIMIT 1").fetchone():
            return
        db.executemany("INSERT INTO stores VALUES (?, ?)",
                       [("central", "Central Kitchen"), ("west", "West Kitchen")])
        catalog = [
            (f"SKU-{category[:2].upper()}{index:02}", name, category)
            for category, names in PRODUCTS.items()
            for index, name in enumerate(names, 1)
        ]
        db.executemany("INSERT INTO products VALUES (?, ?, ?)", catalog)
        rng = random.Random(11)
        prices = {"Pizza": 465, "Sides": 210, "Drinks": 100, "Desserts": 155}
        rows = []
        for store, volume in (("central", 1), ("west", 0.64)):
            for month, period in enumerate(PERIODS, 1):
                for index, (sku, _, category) in enumerate(catalog):
                    units = int((rng.randint(115, 265) + month * 12 + (26 - index) * 7)
                                * volume * (1.10 if month in (5, 8, 12) else 1))
                    orders = int(units / rng.uniform(1.12, 1.36))
                    gross = units * (prices[category] + index % 6 * 12)
                    amounts = [units, orders, rng.randint(0, 9), gross]
                    for minimum, maximum in (
                        (.04, .10), (.003, .016), (.045, .05), (.23, .33), (.028, .045),
                        (.075, .11), (.023, .06), (.034, .063), (.02, .035), (.006, .013),
                        (.008, .017), (.032, .044), (.014, .024), (.014, .026),
                        (.036, .047), (.004, .01),
                    ):
                        amounts.append(round(gross * rng.uniform(minimum, maximum), 2))
                    amounts += [int(orders * rng.uniform(.10, .24)), int(orders * .71),
                                rng.randint(0, 16), rng.randint(45, 120)]
                    rows.append((store, period, sku, *amounts))
        db.executemany(INSERT, rows)


def month_window(period):
    if period not in PERIODS:
        raise ValueError("Choose a month from January through December 2026.")
    year, month = map(int, period.split("-"))
    previous = f"{year - (month == 1)}-{12 if month == 1 else month - 1:02}"
    return previous, calendar.month_abbr[month]


def dashboard(path, store, period, finance, metric, category=None):
    previous, _ = month_window(period)
    allowed = METRICS if finance else {key: METRICS[key] for key in OPS_METRICS}
    if metric not in allowed:
        raise ValueError("Choose a metric available to this workspace role.")
    if category and category not in PRODUCTS:
        raise ValueError("Choose a known product category.")
    headline = ["net_sales", "orders", "gross_margin", "operating_profit"] if finance else [
        "units", "orders", "return_rate", "online_order_share"
    ]
    columns = ", ".join(f"ROUND({expression}, 2) AS {key}" for key, expression in allowed.items())
    source = "FROM facts JOIN products USING (sku) WHERE store = ?"
    category_clause = " AND category = ?" if category else ""
    where_args = (category,) if category else ()
    with connection(path, read_only=True) as db:
        db.execute("BEGIN")
        summaries = {
            row["period"]: dict(row)
            for row in db.execute(f"SELECT period, {columns} {source} AND period IN (?, ?)"
                                  f"{category_clause} GROUP BY period",
                                  (store, period, previous, *where_args))
        }
        trend = [dict(row) for row in db.execute(
            f"SELECT period, ROUND({allowed[metric]}, 2) AS value {source}"
            f" AND period <= ?{category_clause} GROUP BY period ORDER BY period",
            (store, period, *where_args),
        )]
        categories = [dict(row) for row in db.execute(
            f"SELECT category, ROUND({allowed[metric]}, 2) AS value {source}"
            " AND period = ? GROUP BY category ORDER BY value DESC", (store, period)
        )]
        skus = [dict(row) for row in db.execute(
            f"SELECT sku, name, category, {columns} {source} AND period = ?"
            f"{category_clause} GROUP BY sku, name, category ORDER BY {metric} DESC, sku",
            (store, period, *where_args),
        )]
    return {
        "summary": [
            {"key": key, "value": summaries.get(period, {}).get(key),
             "previous": summaries.get(previous, {}).get(key)}
            for key in headline
        ],
        "trend": trend, "categories": categories, "skus": skus,
        "metric": metric, "period": period, "category": category,
    }


def create_job(path, store, key, payload):
    encoded = json.dumps(payload, sort_keys=True, allow_nan=False)
    with connection(path) as db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute(
            "SELECT id, payload FROM jobs WHERE store=? AND idempotency_key=?", (store, key)
        ).fetchone()
        if existing:
            if existing["payload"] != encoded:
                raise ValueError("This idempotency key already belongs to another payload.")
            return existing["id"], False
        job_id = uuid.uuid4().hex
        db.execute("INSERT INTO jobs VALUES (?, ?, ?, 'queued', ?, ?, NULL, NULL)",
                   (job_id, store, key, encoded, time.time()))
        return job_id, True


def next_job(path):
    with connection(path) as db:
        db.execute("BEGIN IMMEDIATE")
        job = db.execute("SELECT id, store, payload FROM jobs WHERE status='queued'"
                         " ORDER BY created LIMIT 1").fetchone()
        if job is None:
            return False
        try:
            db.execute("SAVEPOINT apply_job")
            records = json.loads(job["payload"])
            db.executemany(INSERT, [
                (job["store"], row["period"], row["sku"], *(row["measures"][key] for key in MEASURES))
                for row in records
            ])
            db.execute("RELEASE apply_job")
        except sqlite3.IntegrityError:
            db.execute("ROLLBACK TO apply_job")
            db.execute("RELEASE apply_job")
            db.execute("UPDATE jobs SET status='failed', finished=?, error=? WHERE id=?",
                       (time.time(), "One or more records violated warehouse constraints.", job["id"]))
        else:
            db.execute("UPDATE jobs SET status='complete', finished=? WHERE id=?",
                       (time.time(), job["id"]))
        return True
