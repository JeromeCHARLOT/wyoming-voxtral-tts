#!/usr/bin/env python3
"""Serveur TTS Wyoming qui délègue la synthèse vocale à l'API Mistral (Voxtral)."""

import argparse
import asyncio
import base64
import binascii
import io
import logging
import os
import time
import wave
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import aiohttp
import miniaudio
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.error import Error
from wyoming.event import Event
from wyoming.info import Attribution, Describe, Info, TtsProgram, TtsVoice
from wyoming.server import AsyncEventHandler, AsyncServer
from wyoming.tts import Synthesize

_LOGGER = logging.getLogger("wyoming-voxtral-tts")

VERSION = "1.2.0"
DEFAULT_API_BASE = "https://api.mistral.ai"
DEFAULT_MODEL = "voxtral-mini-tts-3-1"
DEFAULT_VOICE = "fr_marie_neutral"
SECRET_FILE = Path("/run/secrets/mistral_api_key")

# Formats décodables par miniaudio
RESPONSE_FORMATS = ("mp3", "wav", "flac")

# Format PCM envoyé à Home Assistant : 24 kHz, 16 bits, mono
RATE, WIDTH, CHANNELS = 24000, 2, 1
CHUNK_BYTES = 2048 * WIDTH * CHANNELS

# Émotions proposées pour les voix françaises Voxtral 3 (les mêmes que Marie, Voxtral 2).
# Elles sont annoncées comme des voix "voice_3159:happy", traduites en balise dans le texte.
# "whisper" (chuchotement) n'est pas documenté par Mistral, mais fonctionne avec le 3.1.
WHISPER = "whisper"
EMOTIONS = ("happy", "excited", "curious", "sad", "angry", WHISPER)
VOXTRAL3_PREFIX = "voice_"
# Voix Voxtral 2 : ses émotions existent déjà comme voix, sauf le chuchotement
MARIE_NEUTRAL = "fr_marie_neutral"

ATTRIBUTION = Attribution(name="Mistral AI", url="https://mistral.ai/")


class MistralError(Exception):
    """Échec d'un appel à l'API Mistral."""


class MistralTTS:
    """Client minimal des endpoints /v1/audio/speech et /v2/audio/voices."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        api_base: str,
        api_key: str,
        model: str,
        response_format: str,
    ) -> None:
        self.session = session
        self.api_base = api_base.rstrip("/")
        self.headers = {"Authorization": f"Bearer {api_key}"}
        self.model = model
        self.response_format = response_format

    async def _request(self, method: str, path: str, **kwargs) -> dict:
        for attempt in (1, 2):
            try:
                async with self.session.request(
                    method, self.api_base + path, headers=self.headers, **kwargs
                ) as response:
                    if response.status == 200:
                        return await response.json()

                    body = (await response.text())[:500]
                    raise MistralError(f"HTTP {response.status} : {body}")
            except aiohttp.ClientConnectionError as err:
                # Couvre les connexions keep-alive fermées par le serveur distant
                if attempt == 2:
                    raise MistralError(f"Connexion impossible : {err}") from err
                _LOGGER.warning("Connexion à l'API interrompue, nouvel essai : %s", err)
            except asyncio.TimeoutError as err:
                raise MistralError("Délai dépassé") from err
            except (aiohttp.ClientError, ValueError) as err:
                raise MistralError(f"Réponse invalide : {err}") from err

        raise MistralError("Aucune réponse")

    async def speech(self, text: str, voice_id: str) -> bytes:
        """Retourne l'audio encodé (mp3, wav ou flac)."""
        result = await self._request(
            "POST",
            "/v1/audio/speech",
            json={
                "model": self.model,
                "input": text,
                "voice_id": voice_id,
                "response_format": self.response_format,
            },
        )
        try:
            audio = base64.b64decode(result["audio_data"], validate=True)
        except (KeyError, TypeError, binascii.Error) as err:
            raise MistralError("Réponse sans champ audio_data valide") from err
        if not audio:
            raise MistralError("audio_data vide")
        return audio

    async def list_voices(self) -> List[dict]:
        voices: List[dict] = []
        params: Dict[str, str] = {"page_size": "100"}
        for _page in range(20):  # garde-fou de pagination
            result = await self._request("GET", "/v2/audio/voices", params=params)
            voices.extend(result.get("data") or [])
            token = result.get("next_page_token")
            if not token:
                break
            params["page_token"] = token
        return voices


def decode_to_pcm(audio: bytes) -> bytes:
    """Convertit mp3/wav/flac en PCM 16 bits au format attendu par Wyoming."""
    try:
        decoded = miniaudio.decode(
            audio,
            output_format=miniaudio.SampleFormat.SIGNED16,
            nchannels=CHANNELS,
            sample_rate=RATE,
        )
    except miniaudio.MiniaudioError as err:
        raise MistralError(f"Audio illisible : {err}") from err
    return decoded.samples.tobytes()


def language_tag(value: str) -> str:
    """'fr_fr' -> 'fr-FR', 'FR' -> 'fr'."""
    parts = value.strip().replace("_", "-").split("-")
    tag = parts[0].lower()
    if len(parts) > 1 and parts[1]:
        tag += "-" + parts[1].upper()
    return tag


def announced_languages(languages: List[str]) -> List[str]:
    """Regroupe les voix françaises sous "fr" et "fr-FR".

    Home Assistant classe les voix par code exact, alors que l'API déclare
    certaines voix en "fr" et d'autres en "fr_fr".
    """
    tags = [language_tag(lang) for lang in languages]
    if any(tag.split("-")[0] == "fr" for tag in tags):
        tags += ["fr", "fr-FR"]
    return list(dict.fromkeys(tags))


def make_voice(name: str, description: str, languages: List[str]) -> TtsVoice:
    if not languages:
        # Repli : préfixe du slug, ex. "fr_marie_neutral" -> "fr"
        prefix = name.split("_")[0]
        languages = [prefix if len(prefix) == 2 else "fr"]
    return TtsVoice(
        name=name,
        description=description,
        attribution=ATTRIBUTION,
        installed=True,
        version=None,
        languages=announced_languages(languages),
    )


def split_emotion(voice: str) -> Tuple[str, Optional[str]]:
    """'voice_3159:happy' -> ('voice_3159', 'happy') ; sinon la voix telle quelle."""
    voice_id, _, emotion = voice.rpartition(":")
    if voice_id and emotion in EMOTIONS:
        return voice_id, emotion
    return voice, None


def add_emotion(text: str, emotion: Optional[str]) -> str:
    """Ajoute la balise d'émotion, sauf si le texte commence déjà par une balise."""
    if not emotion or text.startswith("[emotion="):
        return text
    return f"[emotion={emotion}]{text}"


def emotion_voices(voices: Dict[str, TtsVoice]) -> Dict[str, TtsVoice]:
    """Variantes d'émotion des voix françaises Voxtral 3, et chuchotement de Marie."""
    used = {voice.description for voice in voices.values()}
    variants: Dict[str, TtsVoice] = {}
    if MARIE_NEUTRAL in voices:
        label = f"Marie - {WHISPER.capitalize()}"
        used.add(label)
        variant = f"{MARIE_NEUTRAL}:{WHISPER}"
        variants[variant] = make_voice(variant, label, voices[MARIE_NEUTRAL].languages)
    for name, voice in voices.items():
        if not name.startswith(VOXTRAL3_PREFIX) or "fr" not in voice.languages:
            continue
        for emotion in EMOTIONS:
            label = f"{voice.description} - {emotion.capitalize()}"
            if label in used:
                # "Marie - Happy" et "Marie - Whisper" désignent déjà la voix Voxtral 2
                label = f"{voice.description} (Voxtral 3) - {emotion.capitalize()}"
            variant = f"{name}:{emotion}"
            variants[variant] = make_voice(variant, label, voice.languages)
    return variants


async def load_voices(client: MistralTTS, default_voice: str) -> List[TtsVoice]:
    """Voix annoncées à Home Assistant, la voix configurée en premier."""
    voices: Dict[str, TtsVoice] = {}
    try:
        for item in await client.list_voices():
            name = item.get("slug") or item.get("id")
            if name:
                voices[name] = make_voice(
                    name, item.get("name") or name, item.get("languages") or []
                )
        variants = emotion_voices(voices)
        _LOGGER.info(
            "%s voix récupérées depuis l'API, %s variantes d'émotion ajoutées",
            len(voices),
            len(variants),
        )
        voices.update(variants)
    except MistralError as err:
        _LOGGER.warning("Liste des voix indisponible (%s) : seule la voix configurée", err)

    default = voices.pop(default_voice, None) or make_voice(default_voice, default_voice, [])
    return [default] + sorted(voices.values(), key=lambda voice: voice.name)


def build_info(model: str, voices: List[TtsVoice]) -> Info:
    return Info(
        tts=[
            TtsProgram(
                name="voxtral",
                description=f"Voxtral TTS (API Mistral, {model})",
                attribution=ATTRIBUTION,
                installed=True,
                version=VERSION,
                voices=voices,
            )
        ]
    )


def save_file(path: Path, data: bytes) -> None:
    """Écriture de debug : une erreur disque ne doit pas bloquer la synthèse."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        _LOGGER.debug("Fichier enregistré : %s", path)
    except OSError as err:
        _LOGGER.error("Impossible d'écrire %s : %s", path, err)


class VoxtralEventHandler(AsyncEventHandler):
    """Gère une connexion Wyoming (une instance par client)."""

    def __init__(
        self,
        info_event: Event,
        client: MistralTTS,
        default_voice: str,
        record_dir: Optional[Path],
        *args,
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.info_event = info_event
        self.client = client
        self.default_voice = default_voice
        self.record_dir = record_dir

    async def handle_event(self, event: Event) -> bool:
        if Describe.is_type(event.type):
            await self.write_event(self.info_event)
            return True

        if not Synthesize.is_type(event.type):
            return True

        request = Synthesize.from_event(event)
        # La voix choisie dans Home Assistant est prioritaire sur la config
        voice_id = (request.voice and request.voice.name) or self.default_voice
        text = " ".join(request.text.split())

        try:
            pcm = await self._synthesize(text, voice_id) if text else b""
        except MistralError as err:
            _LOGGER.error("Erreur de synthèse : %s", err)
            await self.write_event(Error(text=str(err), code="mistral-error").event())
            return False  # la fermeture signale l'échec à Home Assistant

        await self.write_event(AudioStart(rate=RATE, width=WIDTH, channels=CHANNELS).event())
        for offset in range(0, len(pcm), CHUNK_BYTES):
            await self.write_event(
                AudioChunk(
                    rate=RATE,
                    width=WIDTH,
                    channels=CHANNELS,
                    audio=pcm[offset : offset + CHUNK_BYTES],
                ).event()
            )
        await self.write_event(AudioStop().event())
        return True

    async def _synthesize(self, text: str, voice: str) -> bytes:
        voice_id, emotion = split_emotion(voice)
        text = add_emotion(text, emotion)

        base_path: Optional[Path] = None
        if self.record_dir:
            base_path = self.record_dir / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            save_file(base_path.with_suffix(".txt"), f"voix : {voice}\n{text}\n".encode())

        start = time.monotonic()
        audio = await self.client.speech(text, voice_id)
        elapsed = time.monotonic() - start

        if base_path:
            # Fichier tel que reçu de l'API, avant conversion
            save_file(base_path.with_suffix(f".{self.client.response_format}"), audio)

        # Décodage hors de la boucle asyncio pour ne pas bloquer les autres clients
        pcm = await asyncio.to_thread(decode_to_pcm, audio)
        _LOGGER.info(
            "%s caractères, voix=%s, audio %.1f s, réponse en %.2f s",
            len(text),
            voice,
            len(pcm) / (RATE * WIDTH * CHANNELS),
            elapsed,
        )
        _LOGGER.debug("Texte : %s", text)
        return pcm


def env_flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


def read_api_key() -> str:
    """Secret Docker en priorité, sinon variable d'environnement."""
    if SECRET_FILE.is_file():
        key = SECRET_FILE.read_text(encoding="utf-8").strip()
        if key:
            return key
    return os.getenv("MISTRAL_API_KEY", "").strip()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uri", default=os.getenv("WYOMING_URI") or "tcp://0.0.0.0:10200")
    parser.add_argument("--model", default=os.getenv("VOXTRAL_MODEL") or DEFAULT_MODEL)
    parser.add_argument("--voice", default=os.getenv("VOICE_ID") or DEFAULT_VOICE)
    parser.add_argument(
        "--response-format", default=os.getenv("RESPONSE_FORMAT") or "mp3"
    )
    parser.add_argument("--record-audio", action="store_true", default=env_flag("RECORD_AUDIO"))
    parser.add_argument("--record-dir", default=os.getenv("RECORD_DIR") or "/data/output_voice")
    parser.add_argument("--api-base", default=os.getenv("MISTRAL_API_BASE") or DEFAULT_API_BASE)
    parser.add_argument("--timeout", type=float, default=float(os.getenv("API_TIMEOUT") or 30))
    parser.add_argument("--debug", action="store_true", default=env_flag("DEBUG"))
    return parser.parse_args()


async def main() -> None:
    args = parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    api_key = read_api_key()
    if not api_key:
        raise SystemExit("Clé API absente : renseignez MISTRAL_API_KEY dans le fichier .env")

    response_format = args.response_format.strip().lower()
    if response_format not in RESPONSE_FORMATS:
        raise SystemExit(f"RESPONSE_FORMAT doit être parmi : {', '.join(RESPONSE_FORMATS)}")

    record_dir = Path(args.record_dir) if args.record_audio else None

    timeout = aiohttp.ClientTimeout(total=args.timeout)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        client = MistralTTS(session, args.api_base, api_key, args.model, response_format)
        # Chargées une fois au démarrage : redémarrer pour rafraîchir la liste
        voices = await load_voices(client, args.voice)
        info_event = build_info(args.model, voices).event()

        server = AsyncServer.from_uri(args.uri)
        _LOGGER.info(
            "Prêt sur %s | modèle=%s | voix=%s | format=%s | enregistrement=%s",
            args.uri,
            args.model,
            args.voice,
            response_format,
            record_dir or "désactivé",
        )
        await server.run(
            partial(VoxtralEventHandler, info_event, client, args.voice, record_dir)
        )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
