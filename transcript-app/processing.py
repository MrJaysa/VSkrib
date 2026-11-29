import asyncio
import json
import multiprocessing
import os
import queue as queue_module
import re
import traceback
import uuid
from concurrent.futures import ProcessPoolExecutor

from pydub import AudioSegment
from pydub.generators import Sine

from subtitles import build_cues, to_srt

DEVICE = "cpu"
COMPUTE_TYPE = "int8"
MODEL_SIZE = os.environ.get("WHISPER_MODEL", "base")
TRANSCRIBE_TIMEOUT = 900

MASK_PROFANITY = True
MASK_TEXT = "[censored]"

PROFANITY_LIST = {
    "damn", "shit", "hell", "fuck", "bitch",
    "fucking", "fucked", "shitty", "bitches", "goddamn",
}

PAD_MS = 30

_jobs = {}
_jobs_lock = asyncio.Lock()
_job_semaphore = asyncio.Semaphore(1)
_listener = None

_separator = None
_separation_report = None
_model_lock = asyncio.Lock()

_transcriber_pool = None
_progress_queue = None

_worker_model = None
_worker_queue = None

_NON_WORD = re.compile(r"[^a-z0-9']")
_TRAILING_PUNCT = re.compile(r"[^\w']+$")


def set_listener(listener):
    global _listener
    _listener = listener


def _separation_callback(info):
    report = _separation_report
    if report is None or info.get("state") != "start":
        return
    length = info.get("audio_length") or 0
    if not length:
        return
    models = info.get("models") or 1
    index = info.get("model_idx_in_bag") or 0
    offset = info.get("segment_offset") or 0
    report(min(1.0, (index + offset / length) / models))


def _load_separator():
    os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"
    import demucs.api

    kwargs = {
        "model": "htdemucs_ft",
        "shifts": 1,      # Averages 2 passes to catch quiet/layered vocals
        "overlap": 0.25,  # Smooths chunk transitions
    }
    try:
        return demucs.api.Separator(
            **kwargs, callback=_separation_callback, callback_arg={}
        )
    except TypeError:
        return demucs.api.Separator(**kwargs)


async def _get_separator(loop):
    global _separator
    async with _model_lock:
        if _separator is None:
            _separator = await loop.run_in_executor(None, _load_separator)
    return _separator


def _init_worker(progress_queue):
    global _worker_queue
    _worker_queue = progress_queue


def _transcribe_words(vocals_path, token):
    global _worker_model
    import numpy as np
    from faster_whisper import WhisperModel

    if _worker_model is None:
        _worker_model = WhisperModel(
            MODEL_SIZE, device=DEVICE, compute_type=COMPUTE_TYPE
        )

    audio = (
        AudioSegment.from_file(vocals_path)
        .set_frame_rate(16000)
        .set_channels(1)
        .set_sample_width(2)
    )
    samples = np.array(audio.get_array_of_samples(), dtype=np.float32) / 32768.0

    segments, info = _worker_model.transcribe(
        samples,
        beam_size=5,
        word_timestamps=True,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 200, "speech_pad_ms": 200},
        condition_on_previous_text=False,
    )

    words = []
    for segment in segments:
        for word in segment.words or []:
            words.append({"word": word.word, "start": word.start, "end": word.end})
        if _worker_queue is not None and info.duration:
            _worker_queue.put((token, min(1.0, segment.end / info.duration)))
    return words


def _get_transcriber_pool():
    global _transcriber_pool, _progress_queue
    if _transcriber_pool is None:
        context = multiprocessing.get_context("spawn")
        _progress_queue = context.Queue()
        _transcriber_pool = ProcessPoolExecutor(
            max_workers=1,
            mp_context=context,
            initializer=_init_worker,
            initargs=(_progress_queue,),
        )
    return _transcriber_pool, _progress_queue


def _reset_transcriber_pool():
    global _transcriber_pool, _progress_queue
    pool, _transcriber_pool = _transcriber_pool, None
    _progress_queue = None
    if pool is None:
        return
    for process in list(getattr(pool, "_processes", {}).values()):
        process.terminate()
    pool.shutdown(wait=False, cancel_futures=True)


def _read_progress(progress_queue):
    try:
        return progress_queue.get(timeout=0.5)
    except queue_module.Empty:
        return None


async def _pump_progress(loop, progress_queue, token, stop, on_progress):
    while not stop.is_set():
        item = await loop.run_in_executor(None, _read_progress, progress_queue)
        if item is None:
            continue
        item_token, fraction = item
        if item_token == token:
            await on_progress(fraction)


async def _transcribe(loop, vocals_path, on_progress):
    pool, progress_queue = _get_transcriber_pool()
    token = uuid.uuid4().hex
    stop = asyncio.Event()
    pump = asyncio.create_task(
        _pump_progress(loop, progress_queue, token, stop, on_progress)
    )
    try:
        return await asyncio.wait_for(
            loop.run_in_executor(pool, _transcribe_words, vocals_path, token),
            TRANSCRIBE_TIMEOUT,
        )
    except asyncio.TimeoutError:
        _reset_transcriber_pool()
        raise RuntimeError(
            f"Transcription timed out after {TRANSCRIBE_TIMEOUT} seconds"
        )
    except Exception:
        _reset_transcriber_pool()
        raise
    finally:
        stop.set()
        await asyncio.wait({pump}, timeout=2)


async def set_status(job_id, **fields):
    async with _jobs_lock:
        job = _jobs.setdefault(job_id, {"job_id": job_id})
        job.update(fields)
        snapshot = dict(job)
    if _listener is not None:
        try:
            await _listener(job_id, snapshot)
        except Exception:
            traceback.print_exc()


async def create_job(job_id):
    await set_status(job_id, status="queued", progress=0)


async def get_job_status(job_id):
    async with _jobs_lock:
        job = _jobs.get(job_id)
        return dict(job) if job is not None else None


def _normalize(word):
    return _NON_WORD.sub("", word.lower())


def _mark_words(words):
    marked = []
    for word in words:
        raw = word["word"].strip()
        if not raw:
            continue
        censored = _normalize(raw) in PROFANITY_LIST
        if censored and MASK_PROFANITY:
            match = _TRAILING_PUNCT.search(raw)
            text = MASK_TEXT + (match.group(0) if match else "")
        else:
            text = raw
        marked.append({
            "word": text,
            "start": round(word["start"], 3),
            "end": round(word["end"], 3),
            "censored": censored,
        })
    return marked


def _write_transcript_files(output_dir, job_id, words, cues):
    srt_path = os.path.join(output_dir, f"{job_id}_transcript.srt")
    json_path = os.path.join(output_dir, f"{job_id}_transcript.json")

    with open(srt_path, "w", encoding="utf-8") as f:
        f.write(to_srt(cues))

    with open(json_path, "w", encoding="utf-8") as f:
        json.dump({"words": words, "cues": cues}, f, ensure_ascii=False, indent=2)

    return srt_path, json_path


def _merge_ranges(flagged_words, total_ms, pad_ms=PAD_MS):
    ranges = sorted(
        (
            max(0, int(w["start"] * 1000) - pad_ms),
            min(total_ms, int(w["end"] * 1000) + pad_ms),
        )
        for w in flagged_words
    )
    merged = []
    for start, end in ranges:
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def _censor_audio(input_path, flagged_words, beep=False):
    audio = AudioSegment.from_file(input_path)
    ranges = _merge_ranges(flagged_words, len(audio))

    pieces = []
    cursor = 0
    for start, end in ranges:
        pieces.append(audio[cursor:start])
        duration = end - start
        if beep:
            cover = (
                Sine(1000, sample_rate=audio.frame_rate)
                .to_audio_segment(duration=duration, volume=-12.0)
                .set_channels(audio.channels)
                .set_sample_width(audio.sample_width)
            )
        else:
            cover = AudioSegment.silent(
                duration=duration, frame_rate=audio.frame_rate
            ).set_channels(audio.channels)
        pieces.append(cover)
        cursor = end
    pieces.append(audio[cursor:])

    result = pieces[0]
    for piece in pieces[1:]:
        result += piece
    return result


def _build_censored_mix(vocals_path, background_path, flagged_words, beep):
    censored_vocals = _censor_audio(vocals_path, flagged_words, beep=beep)
    background_audio = AudioSegment.from_file(background_path)
    if len(censored_vocals) >= len(background_audio):
        return censored_vocals.overlay(background_audio)
    return background_audio.overlay(censored_vocals)


async def run_job(job_id, input_path, output_dir, beep=True):
    global _separation_report
    try:
        async with _job_semaphore:
            loop = asyncio.get_running_loop()

            await set_status(job_id, status="separating", progress=2)
            separator = await _get_separator(loop)
            import demucs.api

            last_percent = -1

            def report_separation(fraction):
                nonlocal last_percent
                percent = 5 + int(fraction * 40)
                if percent == last_percent:
                    return
                last_percent = percent
                asyncio.run_coroutine_threadsafe(
                    set_status(job_id, progress=percent), loop
                )

            _separation_report = report_separation
            try:
                _, stems = await loop.run_in_executor(
                    None, separator.separate_audio_file, input_path
                )
            finally:
                _separation_report = None

            await set_status(job_id, progress=45)

            foreground = stems["vocals"]
            background = stems["drums"] + stems["bass"] + stems["other"]

            vocals_path = os.path.join(output_dir, f"{job_id}_vocals.wav")
            background_path = os.path.join(output_dir, f"{job_id}_background.wav")

            await loop.run_in_executor(
                None,
                lambda: demucs.api.save_audio(
                    foreground, vocals_path, samplerate=separator.samplerate
                ),
            )
            await loop.run_in_executor(
                None,
                lambda: demucs.api.save_audio(
                    background, background_path, samplerate=separator.samplerate
                ),
            )

            await set_status(job_id, status="transcribing", progress=50)

            async def report(fraction):
                await set_status(job_id, progress=50 + int(fraction * 30))

            raw_words = await _transcribe(loop, vocals_path, report)
            words = _mark_words(raw_words)
            cues = build_cues(words)
            flagged_words = [w for w in words if w["censored"]]
            srt_path, json_path = _write_transcript_files(
                output_dir, job_id, words, cues
            )

            await set_status(job_id, status="censoring", progress=80)
            censored_mix = await loop.run_in_executor(
                None,
                _build_censored_mix,
                vocals_path,
                background_path,
                flagged_words,
                beep,
            )

            await set_status(job_id, progress=90)
            censored_path = os.path.join(output_dir, f"{job_id}_censored_mix.wav")
            await loop.run_in_executor(
                None, lambda: censored_mix.export(censored_path, format="wav")
            )

            await set_status(
                job_id,
                status="done",
                progress=100,
                vocals_file=os.path.basename(vocals_path),
                background_file=os.path.basename(background_path),
                censored_file=os.path.basename(censored_path),
                srt_file=os.path.basename(srt_path),
                json_file=os.path.basename(json_path),
                words=words,
                cues=cues,
                flagged_count=len(flagged_words),
            )
    except Exception as e:
        traceback.print_exc()
        await set_status(job_id, status="error", error=str(e))
    finally:
        try:
            os.remove(input_path)
        except OSError:
            pass