"""HTTP surface. In the container: /health and /jobs. Locally it also serves the same API the Worker exposes."""
import os
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

from app.config import resolve_efforts
from app.jobs import JobRunner
from app.storage import LocalStorage, make_storage

WEB = Path(__file__).resolve().parent.parent / "web"
ID = re.compile(r"^[0-9a-f-]{8,64}$")
EXAMPLE_ID = re.compile(r"^[a-z0-9-]{1,40}$")


class JobRequest(BaseModel):
    id: str
    mode: str = "best"
    openrouter_key: str | None = None
    gemini_key: str | None = None
    efforts: dict[str, str] | None = None  # reasoning levels raised above the tested ones, by step
    free_seconds: float | None = None  # a review on the site's own keys covers at most this much of a video
    cut: bool = False  # a longer video is cut to its first `free_seconds`; otherwise it is refused

    def keys(self) -> dict[str, str] | None:
        if not self.openrouter_key:
            return None
        return dict(openrouter=self.openrouter_key.strip(), gemini=(self.gemini_key or "").strip())

    def levels(self) -> dict[str, str] | None:
        """The requested reasoning levels, refused if any step is unknown or below its tested level."""
        try:
            resolve_efforts(self.efforts)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return self.efforts


def ranged_file(p: Path, request: Request, media_type: str) -> Response:
    """Serves a file, honouring a single Range header so the player can seek."""
    if not p.exists():
        raise HTTPException(404, "not found")
    size = p.stat().st_size
    m = re.match(r"bytes=(\d*)-(\d*)$", request.headers.get("range") or "")
    if not m or (not m.group(1) and not m.group(2)):
        return FileResponse(p, media_type=media_type, headers={"Accept-Ranges": "bytes"})
    if m.group(1):
        start = int(m.group(1))
        end = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
    else:
        start, end = max(0, size - int(m.group(2))), size - 1
    if start >= size:
        raise HTTPException(416, "range not satisfiable")
    with open(p, "rb") as f:
        f.seek(start)
        data = f.read(end - start + 1)
    return Response(data, status_code=206, media_type=media_type, headers={
        "Content-Range": f"bytes {start}-{end}/{size}", "Accept-Ranges": "bytes"})


def create_app() -> FastAPI:
    load_dotenv()
    storage = make_storage()
    runner = JobRunner(storage, Path(os.environ.get("WORK_DIR", "work")))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if os.environ.get("R2_BUCKET"):  # in the container: fetch the speech model while the first upload arrives
            import threading

            from app.speech import load_model
            threading.Thread(target=load_model, daemon=True).start()
        yield

    app = FastAPI(lifespan=lifespan)

    def check(id: str) -> str:
        if not ID.match(id):
            raise HTTPException(400, "bad id")
        return id

    @app.get("/health")
    async def health():
        return {"ok": True, "busy": runner.busy, "queued": runner.queued}

    @app.post("/jobs", status_code=202)
    async def jobs(req: JobRequest):
        runner.submit(check(req.id), req.mode, req.keys(), req.levels(), req.free_seconds, req.cut)
        return {"id": req.id}

    if isinstance(storage, LocalStorage):
        @app.post("/api/uploads")
        async def new_upload():
            id = str(uuid.uuid4())
            return {"id": id, "uploadUrl": f"/api/uploads/{id}/blob"}

        @app.put("/api/uploads/{id}/blob")
        async def upload_blob(id: str, request: Request):
            dst = storage.path(f"uploads/{check(id)}/source")
            dst.parent.mkdir(parents=True, exist_ok=True)
            with open(dst, "wb") as f:
                async for chunk in request.stream():
                    f.write(chunk)
            return {"ok": True}

        @app.post("/api/reviews")
        async def start(req: JobRequest):
            runner.submit(check(req.id), req.mode, req.keys(), req.levels(), req.free_seconds, req.cut)
            return {"id": req.id}

        @app.get("/api/reviews/{id}")
        async def status(id: str):
            job = storage.get_json(f"jobs/{check(id)}/job.json")
            if job is None:
                raise HTTPException(404, "not found")
            return JSONResponse(job)

        @app.get("/api/reviews/{id}/video")
        async def video(id: str, request: Request):
            return ranged_file(storage.path(f"jobs/{check(id)}/proxy.mp4"), request, "video/mp4")

        @app.get("/api/reviews/{id}/evidence/{name}")
        async def evidence(id: str, name: str):
            if not re.match(r"^[\w.-]+\.jpg$", name):
                raise HTTPException(400, "bad name")
            p = storage.path(f"jobs/{check(id)}/evidence/{name}")
            if not p.exists():
                raise HTTPException(404, "not found")
            return FileResponse(p, media_type="image/jpeg")

        def example(id: str) -> str:
            if not EXAMPLE_ID.match(id):
                raise HTTPException(400, "bad id")
            return id

        @app.get("/api/examples")
        async def examples():
            """Episodes reviewed during testing, with the reference notes. Built by scripts/build_examples.py."""
            return JSONResponse(storage.get_json("examples/index.json") or {"examples": []})

        @app.get("/api/examples/{id}")
        async def example_review(id: str):
            data = storage.get_json(f"examples/{example(id)}/review.json")
            if data is None:
                raise HTTPException(404, "not found")
            return JSONResponse(data)

        @app.get("/api/examples/{id}/video")
        async def example_video(id: str, request: Request):
            return ranged_file(storage.path(f"examples/{example(id)}/video.mp4"), request, "video/mp4")

        @app.get("/api/examples/{id}/evidence/{name}")
        async def example_evidence(id: str, name: str):
            if not re.match(r"^[\w.-]+\.jpg$", name):
                raise HTTPException(400, "bad name")
            p = storage.path(f"examples/{example(id)}/evidence/{name}")
            if not p.exists():
                raise HTTPException(404, "not found")
            return FileResponse(p, media_type="image/jpeg")

        @app.get("/diagrams/{name}")
        async def diagram(name: str):
            p = WEB / "diagrams" / name
            if not re.match(r"^[\w.-]+\.svg$", name) or not p.exists():
                raise HTTPException(404, "not found")
            return FileResponse(p, media_type="image/svg+xml")

        @app.get("/")
        async def index():
            return FileResponse(WEB / "index.html", media_type="text/html")

    return app


app = create_app()
