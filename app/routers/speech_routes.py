from fastapi import APIRouter, Depends

from ..auth import require_roles

router = APIRouter(prefix="/api/v1/speech", tags=["speech"])

require_user = require_roles("user")


@router.get("/config")
def speech_config(account=Depends(require_user)):
    """语音能力描述：本实现用浏览器原生 WebSpeech（零依赖、离线可用）。
    接入云端 ASR/TTS（如参考项目的讯飞实时语音）时替换本端点描述即可，客户端协议不变。
    """
    return {
        "asr": {"engine": "browser-webspeech", "lang": "zh-CN", "mode": "push-to-talk"},
        "tts": {"engine": "browser-webspeech", "lang": "zh-CN"},
    }
