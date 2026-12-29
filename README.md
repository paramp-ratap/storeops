# StoreOps

StoreOps is a local retail operations demo with SKU finance, a Text-to-SQL assistant, asynchronous imports, and pizza image inspection. SQLite starts with 24 SKUs across two synthetic stores and 12 reporting months. The Finance role has access to 56 measures, rates, and KPIs.

## Run locally

```powershell
python -m pip install -r requirements.txt
.\Start-StoreOps.ps1
```

Open [StoreOps](http://127.0.0.1:8765). The Windows launcher creates distinct private access tokens and encrypts them for the current Windows account in `%LOCALAPPDATA%\StoreOps\credentials.clixml`. To copy a credential for sign-in, use one of the following commands in a separate PowerShell window opened in the project directory.

| Workspace | Role | Copy a private credential |
| --- | --- | --- |
| Central Kitchen | Finance | `.\Start-StoreOps.ps1 -CopyCredential CentralFinance` |
| West Kitchen | Finance | `.\Start-StoreOps.ps1 -CopyCredential WestFinance` |
| Central Kitchen | Operations | `.\Start-StoreOps.ps1 -CopyCredential Operations` |

Paste the credential into **Workspace access token** and select **Sign in**. Browser sessions use an HttpOnly cookie and expire after eight hours or when the server restarts. Signing out revokes the browser session.

To run Python directly with your own credentials, set `FDE_CENTRAL_TOKEN`, `FDE_WEST_TOKEN`, and `FDE_OPERATIONS_TOKEN` to distinct, randomly generated URL-safe values of 32–128 characters before running `python app.py`. Startup requires all three. The server binds to loopback and seeds `warehouse.sqlite3` on first startup. Use `--database path.sqlite3` for a separate database or `--port 9000` for a different port. All seeded data, store names, and inspection images are synthetic.

## GitHub Codespaces preview

On GitHub, open **Code → Codespaces → Create codespace on main**. Setup installs the CPU detector dependencies, starts a local Qwen2.5-Coder 1.5B model server, and starts StoreOps on forwarded port **8765**. Open the port from the Codespaces **Ports** panel. Keep the forwarded port private to restrict the preview to your GitHub account.

The first startup downloads about 1.1 GB of Qwen weights and a portable llama.cpp CPU runtime. The installer checks both downloads against pinned SHA-256 digests and caches them under the StoreOps state directory. The model listens on loopback port `11434` inside the container. Only the app needs a forwarded port. If you provide your own `FDE_LOCAL_MODEL`, start that model server before running StoreOps.

The startup task generates distinct preview credentials in `~/.local/state/storeops/credentials.json` (or under `$XDG_STATE_HOME`, when set). Open this file in your codespace and copy the token for your role into the sign-in field. Private credentials and the preview database are stored outside the checkout. To use Codespaces secrets, name them `FDE_CENTRAL_TOKEN`, `FDE_WEST_TOKEN`, and `FDE_OPERATIONS_TOKEN`. Existing secrets take precedence over generated values.

The preview runs while the codespace is active. GitHub Pages can host static files and does not run the Python API, SQLite database, or detector.

## Product scope and KPI definitions

| Workflow | Example stakeholder | Decision or action | KPI |
| --- | --- | --- | --- |
| Monthly financial review | Retail finance lead | Identify product and category profitability changes | Net sales, gross margin, operating profit |
| Sales operations | Store operations lead | Compare demand and return rates across SKU groups | Orders, units, return rate, online order share |
| Data integration | Platform engineer | Route client records to the right store and monitor completion | Import completion, failure, and p95 elapsed time |
| Pizza inspection | Quality lead | Locate and review targeted toppings in an image | Per-class detections, localization precision and recall |

Net sales are gross sales minus discounts and refunds. Gross margin divides gross profit by net sales. Gross profit deducts ingredient and packaging costs. Operating profit also deducts fulfillment and allocated overhead. Orders are **SKU-level order counts** and can count a multi-SKU order more than once when aggregated. Category and monthly percentages use ratios of sums. A missing comparison month or a zero denominator displays an em dash. Amounts are in INR.

The overview supports month, category and metric filters, monthly trends, category comparisons, and searchable SKU rows. The metric selector exposes the full role-authorized catalog.

## Text-to-SQL

Every question goes through a local AI model. The model chooses a catalog metric, grouping, filters, and optional ranking from the meaning of the question. Try “How many items did we move each month?” or “Which three pizzas earned the most operating profit in December 2026?”

Start a local model server, then set `FDE_LOCAL_MODEL` before starting StoreOps. For example, with [Ollama](https://docs.ollama.com/api/openai-chat-completions) running on Windows:

```powershell
ollama pull qwen2.5-coder:3b
$env:FDE_LOCAL_MODEL = 'qwen2.5-coder:3b'
.\Start-StoreOps.ps1
```

The endpoint must support `POST /v1/chat/completions` with a JSON-schema response format on loopback port `11434` or the port in `FDE_MODEL_PORT`. Start the model server in the same host or container as StoreOps. With no model configured, only SQL Assistant is unavailable. It reports the setup error instead of supplying template results.

The planner sends the question and the public catalog schema to the local model. It sends no warehouse rows, credentials, or query results. The server validates the proposed plan and enforces role permissions before compiling SQL. The model may identify a workspace named in the question. Store scope always comes from the authenticated session. Unsupported questions receive a clarification prompt.

The service derives store scope from the authenticated session. It binds store and filter values as parameters and runs server-compiled SQL through SQLite in read-only mode with an authorizer, a query deadline, and a row cap of 50. The audit table records role, store, template, outcome, and duration. Raw questions, results, and credentials are excluded from those audit records.

## APIs and routing

| API | Purpose |
| --- | --- |
| `GET /api/health` | Check service status and model readiness |
| `POST /api/session`, `DELETE /api/session` | Sign in with a private workspace credential or sign out the browser session |
| `GET /api/catalog` | List products, reporting periods, and workspace context |
| `GET /api/metrics` | List the measures and units available to the caller |
| `GET /api/dashboard` | Fetch KPIs, trend, category breakdown, and SKU values |
| `POST /api/query` | Execute an authorized question and return SQL, parameters, and rows |
| `POST /api/ingestions` | Queue validated SKU-month upserts with an idempotency key |
| `GET /api/ingestions/{id}` | Read the status and timing of an import in the caller's workspace |
| `POST /api/detections` | Detect toppings from a base64-encoded image |

Authenticated APIs accept a signed-in browser session or `Authorization: Bearer <token>` for API clients. Dashboard parameters are `period`, `category`, and `metric`. The query endpoint accepts `{"question":"net sales by month"}`; the detector accepts `{"image":"<base64>"}` and returns normalized `[left, top, right, bottom]` boxes.

The import endpoint accepts `{"records":[…]}` and requires an `Idempotency-Key` header. **Data Imports → Load example** shows the complete record shape. The worker uses the caller's store scope for all rows, applies the batch atomically, and persists the outcome. An accepted job stays queued across restarts until its transaction commits. Repeating a payload with the same key returns the existing job ID. Reusing that key with a different payload returns HTTP 409. The example upserts the December values for `SKU-PI01` in the selected store.

## Verification

```powershell
python -m unittest discover -s tests -v
python benchmark.py
python detector.py
```

The benchmark compares one committed SQLite upsert per row with a batched transaction. Its result is machine- and workload-dependent. The résumé's production latency figure requires the original workload and baseline.

The detector pretrains on simplified generated pizza images and fine-tunes on generated images with lighting, texture, and topping distractors. The bundled evaluation uses 60 held-out synthetic images and matches same-class detections at IoU ≥ 0.50. At confidence 0.56, precision rose from 40.6% to 73.5% and recall from 57.4% to 75.3%. Real-image performance requires a separate evaluation on labeled real images. The `detector.py` command retrains and overwrites the local checkpoint, sample, and evaluation file.
