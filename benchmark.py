import argparse
import itertools
import math
import tempfile
import time
from pathlib import Path

from warehouse import INSERT, MEASURES, connection, initialize


def p95(samples):
    return sorted(samples)[math.ceil(len(samples) * .95) - 1]


def run(trials, size):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "benchmark.sqlite3"
        initialize(path)
        with connection(path) as db:
            db.execute("PRAGMA synchronous = FULL")
            rows = [tuple(row) for row in db.execute(
                f"SELECT store, period, sku, {', '.join(MEASURES)} FROM facts WHERE store=? LIMIT ?",
                ("central", size),
            )]
            sales_index = 3 + MEASURES.index("gross_sales")
            revised = [(*row[:sales_index], row[sales_index] + 1, *row[sales_index + 1:])
                       for row in rows]
            datasets = itertools.cycle((revised, rows))

            def measure(batch):
                payload = next(datasets)
                start = time.perf_counter()
                if batch:
                    with db:
                        db.executemany(INSERT, payload)
                else:
                    for row in payload:
                        with db:
                            db.execute(INSERT, row)
                return (time.perf_counter() - start) * 1000

            measure(False)
            measure(True)
            single, batch = [], []
            for index in range(trials):
                runs = [(False, single), (True, batch)]
                if index % 2:
                    runs.reverse()
                for mode, results in runs:
                    results.append(measure(mode))
    old, new = p95(single), p95(batch)
    print(f"{trials} trials · {len(rows)} SKU-month upserts per trial")
    print(f"One transaction per row p95: {old:.2f} ms")
    print(f"One transaction per batch p95: {new:.2f} ms")
    print(f"Observed p95 reduction: {old - new:.2f} ms")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Benchmark local SQLite upserts with durable commits.")
    parser.add_argument("--trials", type=int, default=25)
    parser.add_argument("--rows", type=int, default=200)
    args = parser.parse_args()
    if args.trials < 2 or not 1 <= args.rows <= 250:
        parser.error("Use at least two trials and a batch size from 1 to 250.")
    run(args.trials, args.rows)
