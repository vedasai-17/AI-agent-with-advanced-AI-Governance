from fastapi import FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from .documents import LIMIT_BYTES, read_pages

app = FastAPI(docs_url=None, redoc_url=None)


@app.post("/read")
async def read(request: Request):
    data = bytearray()
    async for part in request.stream():
        data.extend(part)
        if len(data) > LIMIT_BYTES:
            raise HTTPException(413, "File exceeds 8 MiB")
    try:
        return {"pages": await run_in_threadpool(read_pages, bytes(data))}
    except Exception:
        raise HTTPException(422, "Document could not be read")
