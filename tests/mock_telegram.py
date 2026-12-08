"""Tiny stand-in for the Telegram Bot API (tests only)."""
import threading
from fastapi import FastAPI, Request
import uvicorn

app = FastAPI()
UPDATES, SENT = [], []
_n = [100]


def push(chat_id, text):
    _n[0] += 1
    UPDATES.append({"update_id": _n[0], "message": {"message_id": _n[0], "chat": {"id": int(chat_id)}, "text": text}})


@app.post("/bot{token}/{method}")
async def api(token: str, method: str, request: Request):
    p = await request.json() if (await request.body()) else {}
    if method == "getUpdates":
        off = p.get("offset", 0)
        return {"ok": True, "result": [u for u in UPDATES if u["update_id"] >= off]}
    if method == "sendMessage":
        SENT.append(p)
        return {"ok": True, "result": {"message_id": 9000 + len(SENT)}}
    return {"ok": True, "result": True}


def serve(port=18082):
    t = threading.Thread(target=uvicorn.run, args=(app,), kwargs={"port": port, "log_level": "error"}, daemon=True)
    t.start()
    return t
