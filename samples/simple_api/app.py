from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI(title="Simple Sample API", version="0.1.0")


class EchoRequest(BaseModel):
    message: str


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/echo")
def echo(payload: EchoRequest) -> dict[str, str]:
    return {"echo": payload.message}
