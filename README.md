# Business Copilot

Retail operations dashboard with React, FastAPI, a store assistant and supplier calling integrations.

![Retail dashboard showing synthetic sales, expenses and inventory](docs/overview.png)

## Try the expense ledger

Open **Expenses**, choose **Add expense**, enter a description and amount, then save. The entry survives a page reload. The supplier and voice panels connect to the optional Python service.

<details><summary>View a saved expense</summary>

![Expense ledger after adding a sample packing supplies purchase](docs/expense-ledger.png)

</details>

## Run locally

Node 22+ and Python 3.12+ with uv.

```sh
npm --prefix dashboard ci
npm --prefix dashboard run dev
```

To run the API, set OPERATOR_API_KEY to a new private value in a local root .env file, then run uv sync and uv run uvicorn operator_os.main:app --port 8000. Restart the dashboard so its local server can read the same setting. Provider-backed voice and calling require the corresponding credentials in [config.py](src/operator_os/config.py).

## Source layout

[dashboard/src/](dashboard/src/) contains the React views, metrics and store records. [dashboard/server/](dashboard/server/) proxies assistant and calling requests. [src/operator_os/](src/operator_os/) implements the FastAPI service, database layer, speech and supplier integrations.

## Verify

```sh
npm --prefix dashboard run build
```
