from fastapi import FastAPI

app = FastAPI(title="Uniblox checkout and rewards service")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
