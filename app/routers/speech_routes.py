"""Optional PCM transcription and speech synthesis for the native client."""

import asyncio
import base64
import hmac
import json
import os
import uuid
from email.utils import formatdate
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from pydantic import BaseModel, Field
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from ..auth import authenticate, bearer_token, require_roles
from ..db import SessionLocal
from ..errors import api_error

router = APIRouter(prefix="/api/v1/speech", tags=["speech"])
require_user = require_roles("user")


def credentials(tts=False):
    return tuple(
        (os.getenv("XUNFEI_TTS_" + k) if tts else "") or os.getenv("XUNFEI_" + k, "")
        for k in ("APP_ID", "API_KEY", "API_SECRET")
    )


def encoded(data):
    return base64.b64encode(data).decode("ascii")


def signed(url, creds):
    parsed = urlsplit(url)
    date = formatdate(usegmt=True)
    source = f"host: {parsed.netloc}\ndate: {date}\nGET {parsed.path} HTTP/1.1"
    sig = encoded(hmac.digest(creds[2].encode(), source.encode(), "sha256"))
    auth = f'api_key="{creds[1]}", algorithm="hmac-sha256", headers="host date request-line", signature="{sig}"'
    return (
        url + "?" + urlencode(dict(host=parsed.netloc, date=date, authorization=encoded(auth.encode())))
    )


def settings():
    provider = os.getenv("TTS_PROVIDER", "xunfei")
    options = {
        "xunfei": (all(credentials(True)), "xiaoyan"),
        "doubao": (
            bool(os.getenv("DOUBAO_TTS_APP_ID") and os.getenv("DOUBAO_TTS_API_KEY")),
            "BV700_streaming",
        ),
        "compatible": (bool(os.getenv("TTS_URL")), "alloy"),
    }
    enabled, voice = options.get(provider, (False, ""))
    return dict(
        provider=provider, enabled=enabled, voice=os.getenv("TTS_VOICE") or voice, max_text_chars=500
    )


@router.get("/config")
def speech_config(account=Depends(require_user)):
    return {
        "asr": {
            "engine": "xunfei" if all(credentials()) else "browser-webspeech",
            "lang": "zh-CN",
            "mode": "push-to-talk",
        },
        "tts": {
            "engine": settings()["provider"] if settings()["enabled"] else "browser-webspeech",
            "lang": "zh-CN",
        },
    }


@router.get("/tts/config")
def tts_config(account=Depends(require_user)):
    return settings()


class Speech(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    voice: str = Field("", max_length=64)


async def synthesize(provider, voice, text):
    if provider == "xunfei":
        creds = credentials(True)
        url = signed("wss://tts-api.xfyun.cn/v2/tts", creds)
        async with connect(url, open_timeout=5) as ws:
            await ws.send(
                json.dumps(
                    {
                        "common": {"app_id": creds[0]},
                        "business": {"aue": "lame", "vcn": voice, "tte": "UTF8", "sfl": 1},
                        "data": {"status": 2, "text": encoded(text.encode())},
                    }
                )
            )
            result = bytearray()
            async for msg in ws:
                part = json.loads(msg)
                if part.get("code") != 0:
                    raise ValueError()
                result.extend(base64.b64decode(part["data"].get("audio", "")))
                if part["data"]["status"] == 2:
                    return bytes(result)
        raise ValueError()
    async with httpx.AsyncClient(timeout=15) as client:
        if provider == "doubao":
            key = os.environ["DOUBAO_TTS_API_KEY"]
            response = await client.post(
                "https://openspeech.bytedance.com/api/v1/tts",
                headers={"Authorization": "Bearer;" + key},
                json={
                    "app": {
                        "appid": os.environ["DOUBAO_TTS_APP_ID"],
                        "token": key,
                        "cluster": os.getenv("DOUBAO_TTS_CLUSTER", "volcano_tts"),
                    },
                    "user": {"uid": "mini-guide"},
                    "audio": {"voice_type": voice, "encoding": "mp3"},
                    "request": {
                        "reqid": str(uuid.uuid4()),
                        "text": text,
                        "text_type": "plain",
                        "operation": "query",
                    },
                },
            )
            return base64.b64decode(response.raise_for_status().json()["data"])
        key = os.getenv("TTS_API_KEY")
        response = await client.post(
            os.environ["TTS_URL"],
            headers={"Authorization": "Bearer " + key} if key else {},
            json={
                "model": os.getenv("TTS_MODEL", "tts-1"),
                "input": text,
                "voice": voice,
                "response_format": "mp3",
            },
        )
        return response.raise_for_status().content


@router.post("/tts")
async def speech(data: Speech, account=Depends(require_user)):
    cfg = settings()
    if not cfg["enabled"]:
        raise api_error(501, "tts_not_enabled", "未配置语音合成")
    try:
        audio = await asyncio.wait_for(
            synthesize(cfg["provider"], data.voice or cfg["voice"], data.text), 20
        )
        if not audio:
            raise ValueError()
        return Response(audio, media_type="audio/mpeg", headers={"Cache-Control": "no-store"})
    except (TimeoutError, WebSocketException, httpx.HTTPError, OSError, KeyError, ValueError, TypeError):
        raise api_error(502, "tts_failed", "语音合成服务不可用")


@router.get("/realtime")
def upgrade(account=Depends(require_user)):
    raise api_error(426, "upgrade_required", "请使用 WebSocket 连接")


async def transcribe(ws, creds):
    url = signed("wss://iat-api.xfyun.cn/v2/iat", creds)
    async with connect(url, open_timeout=5) as upstream:

        async def send_pcm():
            first = True
            uploaded = 0
            while True:
                frame = await ws.receive()
                if frame["type"] == "websocket.disconnect":
                    return
                audio = frame.get("bytes") or b""
                command = json.loads(frame["text"]).get("type") if frame.get("text") else ""
                if command == "cancel":
                    return
                if command == "start" or (not audio and command != "end"):
                    continue
                uploaded += len(audio)
                if uploaded > 2_000_000:
                    raise ValueError()
                payload = {
                    "data": {
                        "status": 2 if command == "end" else int(not first),
                        "format": "audio/L16;rate=16000",
                        "encoding": "raw",
                        "audio": encoded(audio),
                    }
                }
                if first:
                    payload.update(
                        common={"app_id": creds[0]},
                        business={"language": "zh_cn", "domain": "iat", "accent": "mandarin"},
                    )
                    first = False
                await upstream.send(json.dumps(payload))
                if command == "end":
                    await upstream.wait_closed()
                    return

        async def results():
            parts = {}
            async for msg in upstream:
                event = json.loads(msg)
                if event.get("code") != 0:
                    raise ValueError()
                data = event["data"]
                result = data.get("result", {})
                if result.get("ws"):
                    parts[int(result.get("sn", len(parts)))] = "".join(
                        w["cw"][0]["w"] for w in result["ws"] if w.get("cw")
                    )
                final = data.get("status") == 2
                await ws.send_json(
                    {
                        "type": "final" if final else "partial",
                        "text": "".join(parts[i] for i in sorted(parts)),
                        "seq": len(parts),
                    }
                )
                if final:
                    return

        await ws.send_json({"type": "ready"})
        tasks = [asyncio.create_task(fn()) for fn in (send_pcm, results)]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


@router.websocket("/realtime")
async def realtime(ws: WebSocket):
    try:
        with SessionLocal() as db:
            account = authenticate(bearer_token(ws), ws, db)
            if account.role != "user":
                raise HTTPException(403)
    except HTTPException:
        await ws.close(code=1008)
        return
    await ws.accept()
    creds = credentials()
    try:
        if not all(creds):
            await ws.send_json(
                {"type": "error", "code": "speech_not_enabled", "message": "未配置实时识别"}
            )
        else:
            await asyncio.wait_for(transcribe(ws, creds), 70)
    except WebSocketDisconnect:
        return
    except (TimeoutError, OSError, WebSocketException, ValueError, TypeError, KeyError, AttributeError):
        await ws.send_json(
            {"type": "error", "code": "speech_recognition_failed", "message": "语音识别失败"}
        )
    await ws.close()
