from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from validator import validate_request
from engine import NightWatchEngine

app = FastAPI(title="Night Watch Fraud Rule Engine")
engine = NightWatchEngine()


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    is_valid, error_code, status_code = validate_request(payload)
    if not is_valid:
        return JSONResponse(status_code=status_code, content={"error": error_code})

    res_status, res_body = await engine.process_event(payload)
    return JSONResponse(status_code=res_status, content=res_body)
