"""Private recordings and source images for signed-in voice users."""
from contextlib import ExitStack, suppress
from datetime import datetime, timezone
from functools import lru_cache
import json
from pathlib import Path
from typing import Literal
from uuid import UUID
import wave

import fitz
import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from api.plant_actions import plant_user
from configs.settings import get_settings

router = APIRouter(prefix="/voice", tags=["voice"])
FILES = {"operator": "operator.wav", "assistant": "assistant.wav", "transcript": "transcript.jsonl"}


@lru_cache(maxsize=1)
def fallback_speech_model():
    from faster_whisper import WhisperModel

    model = Path(get_settings().whisper_model_dir)
    if not (model / "model.bin").is_file():
        raise FileNotFoundError(model)
    return WhisperModel(str(model), device="cpu", compute_type="int8", cpu_threads=4)


def recover_transcript(pcm):
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
    segments, info = fallback_speech_model().transcribe(
        samples, beam_size=3, vad_filter=True, condition_on_previous_text=False,
    )
    return " ".join(segment.text.strip() for segment in segments).strip(), info.language


def user_recordings(user_id):
    return Path(get_settings().voice_sessions_dir) / str(UUID(str(user_id)))


class VoiceRecording:
    def __init__(self, user_id, session_id):
        self.directory = user_recordings(user_id) / str(UUID(str(session_id)))
        self.files = ExitStack()
        self.tracks = {}

    def __enter__(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        try:
            for speaker, rate in (("operator", 16000), ("assistant", 24000)):
                track = self.files.enter_context(wave.open(str(self.directory / FILES[speaker]), "wb"))
                track.setparams((1, 2, rate, 0, "NONE", "not compressed"))
                self.tracks[speaker] = track
            self.transcript = self.files.enter_context((self.directory / FILES["transcript"]).open(
                "w", encoding="utf-8", buffering=1
            ))
        except BaseException:
            self.files.close()
            raise
        return self

    def audio(self, speaker, pcm):
        self.tracks[speaker].writeframesraw(pcm)

    def text(self, speaker, text, language_code=None):
        timestamp = datetime.now(timezone.utc).isoformat()
        message = {"timestamp": timestamp, "speaker": speaker, "text": text}
        if language_code:
            message["language_code"] = language_code
        self.transcript.write(json.dumps(message, ensure_ascii=False) + "\n")

    def __exit__(self, *_):
        self.files.close()
        (self.directory / ".complete").touch()


@router.get("/recordings")
def recordings(user=Depends(plant_user)):
    root = user_recordings(user.user_id)
    completed = sorted(root.glob("*/.complete"), key=lambda file: file.stat().st_mtime, reverse=True)
    return {"recordings": [
        {"id": file.parent.name, "saved_at": datetime.fromtimestamp(file.stat().st_mtime, timezone.utc)}
        for file in completed[:50]
    ]}


@router.get("/recordings/{session_id}/{kind}")
def download_recording(session_id: UUID, kind: Literal["operator", "assistant", "transcript"],
                       user=Depends(plant_user)):
    directory = user_recordings(user.user_id) / str(session_id)
    file = directory / FILES[kind]
    if not (directory / ".complete").is_file() or not file.is_file():
        raise HTTPException(404, "Recording not found.")
    return FileResponse(file, filename=file.name, media_type="audio/wav" if kind != "transcript" else "text/plain")


def page_image(file, page_number, render=False):
    with fitz.open(file) as document:
        if page_number < 1 or page_number > len(document):
            return None
        page = document[page_number - 1]
        images = [fitz.Rect(image["bbox"]) & page.rect for image in page.get_image_info()]
        photo = any(image.width >= 24 and image.height >= 24 for image in images)
        diagram = any(
            path["rect"].width >= 24 and path["rect"].height >= 24 and any(
                item[0] == "c" or
                (item[0] == "l" and abs(item[1].x - item[2].x) > 4 and abs(item[1].y - item[2].y) > 4)
                for item in path["items"]
            )
            for path in page.get_drawings()
        )
        if not photo and not diagram:
            return None
        if render:
            scale = min(1.5, 1200 / max(page.rect.width, page.rect.height))
            return page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).tobytes("png")
        return True


async def citation_images(citations, user):
    from api.main import get_document_file

    references = []
    seen = set()
    for citation in citations:
        document, page = citation.get("doc_id"), citation.get("page")
        if not document or not page or (document, page) in seen:
            continue
        seen.add((document, page))
        with suppress(HTTPException, OSError, ValueError, RuntimeError):
            file = await get_document_file(document, user)
            if file.media_type == "application/pdf" and await run_in_threadpool(page_image, file.path, page):
                references.append({"doc_id": document, "page": page, "source": citation["source"]})
    return references


@router.get("/references/{doc_id}/{page}")
async def reference_image(doc_id: UUID, page: int, user=Depends(plant_user)):
    from api.main import get_document_file

    file = await get_document_file(str(doc_id), user)
    if file.media_type != "application/pdf":
        raise HTTPException(404, "Reference image not found.")
    image = await run_in_threadpool(page_image, file.path, page, True)
    if image is None:
        raise HTTPException(404, "Reference image not found.")
    return Response(image, media_type="image/png", headers={"Cache-Control": "private, no-store"})
