#!/usr/bin/env python3
"""Client de test : demande une synthèse comme le ferait Home Assistant."""

import argparse
import asyncio
import wave

from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.client import AsyncTcpClient
from wyoming.error import Error
from wyoming.info import Describe, Info
from wyoming.tts import Synthesize, SynthesizeVoice


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--say", required=True, help="Phrase à synthétiser")
    parser.add_argument("--voice", help="Voix (sinon celle du serveur)")
    parser.add_argument("--out", default="/tmp/tts_test.wav")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=10201)
    args = parser.parse_args()

    async with AsyncTcpClient(args.host, args.port) as client:
        await client.write_event(Describe().event())
        event = await client.read_event()
        assert event is not None and Info.is_type(event.type)
        program = Info.from_event(event).tts[0]
        names = [voice.name for voice in program.voices]
        print(f"Serveur : {program.name}, {len(names)} voix, par défaut {names[0]}")

        voice = SynthesizeVoice(name=args.voice) if args.voice else None
        await client.write_event(Synthesize(text=args.say, voice=voice).event())

        wav_file = None
        frames = 0
        while True:
            event = await client.read_event()
            if event is None:
                raise SystemExit("Connexion fermée sans audio complet")
            if Error.is_type(event.type):
                raise SystemExit(f"Erreur serveur : {Error.from_event(event).text}")
            if AudioStart.is_type(event.type):
                start = AudioStart.from_event(event)
                wav_file = wave.open(args.out, "wb")
                wav_file.setframerate(start.rate)
                wav_file.setsampwidth(start.width)
                wav_file.setnchannels(start.channels)
            elif AudioChunk.is_type(event.type):
                chunk = AudioChunk.from_event(event)
                wav_file.writeframes(chunk.audio)
                frames += chunk.samples
            elif AudioStop.is_type(event.type):
                wav_file.close()
                rate = start.rate
                print(f"Audio : {frames / rate:.2f} s à {rate} Hz -> {args.out}")
                return


if __name__ == "__main__":
    asyncio.run(main())
