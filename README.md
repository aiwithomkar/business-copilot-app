# Business Copilot

Retail operations dashboard with React, FastAPI, a store assistant and supplier calling integrations.

Explore sales, stock, suppliers, expenses and reports with fictional store records. Record a sale to see the stock balance change, or prepare a replenishment request. The dashboard persists edits in the browser.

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
