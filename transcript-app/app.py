import asyncio
import os
import uuid

import socketio
from hypercorn.asyncio import serve
from hypercorn.config import Config
from quart import Quart, request, jsonify, render_template, send_from_directory

import processing

UPLOAD_DIR = "uploads"
OUTPUT_DIR = "output"
ALLOWED_EXTENSIONS = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac"}
os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(OUTPUT_DIR, exist_ok=True)

app = Quart(__name__)
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024

sio = socketio.AsyncServer(async_mode="asgi")
asgi_app = socketio.ASGIApp(sio, app)

_tasks = set()


async def notify(job_id, job):
    await sio.emit("job_update", job, to=job_id)


processing.set_listener(notify)


@sio.event
async def subscribe(sid, data):
    job_id = (data or {}).get("job_id")
    job = await processing.get_job_status(job_id) if job_id else None
    if job is None:
        await sio.emit(
            "job_update",
            {"job_id": job_id, "status": "error", "error": "Job not found"},
            to=sid,
        )
        return
    await sio.enter_room(sid, job_id)
    await sio.emit("job_update", job, to=sid)


@app.errorhandler(413)
async def too_large(_e):
    return jsonify({"error": "File too large"}), 413


@app.route("/")
async def index():
    return await render_template("index.html")


@app.route("/api/upload", methods=["POST"])
async def upload():
    files = await request.files
    audio = files.get("file")
    if audio is None or not audio.filename:
        return jsonify({"error": "No file uploaded"}), 400

    ext = os.path.splitext(audio.filename)[1].lower() or ".mp3"
    if ext not in ALLOWED_EXTENSIONS:
        return jsonify({"error": f"Unsupported file type: {ext}"}), 400

    job_id = str(uuid.uuid4())
    input_path = os.path.join(UPLOAD_DIR, f"{job_id}{ext}")
    await audio.save(input_path)

    await processing.create_job(job_id)
    task = asyncio.create_task(
        processing.run_job(job_id, input_path, OUTPUT_DIR)
    )
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)

    return jsonify({"job_id": job_id})


@app.route("/output/<path:filename>")
async def output_file(filename):
    return await send_from_directory(OUTPUT_DIR, filename)


if __name__ == "__main__":
    config = Config()
    config.bind = ["127.0.0.1:8000"]
    asyncio.run(serve(asgi_app, config))