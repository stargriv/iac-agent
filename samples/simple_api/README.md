# Simple Python API Sample

This sample uses FastAPI and Uvicorn.

## Run

```bash
pip install -r requirements.txt
uvicorn app:app --reload
```

The API will be available at `http://127.0.0.1:8000`.

## Endpoints

- `GET /health` returns a basic health status.
- `POST /echo` accepts JSON and returns it back.

Example request:

```bash
curl -X POST http://127.0.0.1:8000/echo \
  -H "Content-Type: application/json" \
  -d '{"message":"hello"}'
```
