# Agent instructions

This demo project processes incoming jobs.

## Commands

- Run the test suite: `npm run test`
- Build the application: `npm run buld`
- Format the code: `make fmt`

```bash
cd frontend
npm run dev
```

## Code map

- The worker entry point is `src/worker.py::Worker.run`.
- Job validation lives in `src/worker.py::validate_job`.
- Retry settings are in `config/settings.json::retries`.
- The old scheduler was removed, but this line still mentions `src/scheduler.py`.
- Parsing helpers are in `src/parser.py`.

[Setup guide](docs/setup.md#installation) · [Architecture](docs/setup.md#architecture)

<!-- doc-anchor: env QUEUE_URL REDIS_URL -->
<!-- doc-anchor: track src/storage.py -->
