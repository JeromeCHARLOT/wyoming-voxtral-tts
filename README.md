# wyoming-voxtral-tts

Serveur TTS au protocole Wyoming pour Home Assistant, qui synthétise avec l'API Mistral
(`POST https://api.mistral.ai/v1/audio/speech`).

    Home Assistant -> Wyoming :10201 -> API Mistral

L'API renvoie l'audio en base64 (`audio_data`). Il est décodé puis envoyé à Home
Assistant en PCM 24 kHz, 16 bits, mono. La phrase complète est synthétisée avant le
début de la lecture (pas de streaming).

## Installation

    cd /root/sandbox/wyoming-voxtral-tts
    cp .env.example .env
    chmod 600 .env
    nano .env                 # renseigner MISTRAL_API_KEY
    docker compose up -d --build
    docker compose logs -f

Après une modification de `.env` : `docker compose up -d` (un `restart` ne suffit pas).

## Configuration (`.env`)

| Variable          | Défaut                 | Rôle |
|-------------------|------------------------|------|
| `MISTRAL_API_KEY` | (obligatoire)          | Secret envoyé en `Authorization: Bearer` |
| `VOXTRAL_MODEL`   | `voxtral-mini-tts-3-1` | Modèle de synthèse |
| `VOICE_ID`        | `fr_marie_neutral`     | Voix par défaut |
| `RESPONSE_FORMAT` | `mp3`                  | `mp3`, `wav` ou `flac` |
| `RECORD_AUDIO`    | `false`                | Enregistre les requêtes dans `output_voice/` |
| `DEBUG`           | `false`                | Logs détaillés, texte inclus |
| `WYOMING_PORT`    | `10201`                | Port publié sur l'hôte |

## Voix

Au démarrage, le serveur lit `GET /v2/audio/voices` et annonce les voix à Home
Assistant, `VOICE_ID` en premier. Si l'appel échoue, seule `VOICE_ID` est annoncée.
Les voix françaises sont annoncées à la fois en `fr` et en `fr-FR`, pour apparaître
toutes dans Home Assistant quelle que soit la variante choisie dans le pipeline.

Les 6 voix françaises Voxtral 3 ont aussi des variantes d'émotion : happy, excited,
curious, sad, angry et whisper. Exemple : « Julien - Happy », soit `voice_3159:happy` dans
`VOICE_ID`. Le serveur ajoute la balise `[emotion=happy]` au début du texte. À réserver
aux phrases courtes : selon Mistral, une balise devant une longue phrase peut couper
l'audio à une virgule.

« Whisper » fait chuchoter la voix. « Marie - Whisper » (`fr_marie_neutral:whisper`)
existe aussi pour la voix par défaut. Mistral ne documente pas cette balise : elle peut
cesser de fonctionner, et la phrase serait alors dite normalement.

Après un échec ou l'ajout d'une voix : `docker compose restart`, puis recharger
l'intégration dans Home Assistant.

## Test

    docker run --rm --network host -v "$PWD/test_client.py:/app/test_client.py:ro" \
      -v "$PWD/output_voice:/out" --entrypoint python wyoming-voxtral-tts:latest \
      test_client.py --say "Bonjour, je suis la nouvelle voix de la maison" \
      --out /out/test.wav

Chaque test avec une vraie clé consomme l'API Mistral.

## Home Assistant

1. Paramètres > Appareils et services > Ajouter une intégration > **Wyoming Protocol**
2. Hôte `192.168.20.77`, port `10201`
3. Paramètres > Assistants vocaux > pipeline utilisé par l'Echo Dot >
   Synthèse vocale : **voxtral**, puis choisir la voix

Pour revenir à Piper, resélectionnez-le dans le pipeline.

## Confidentialité

- Chaque texte à prononcer est envoyé à Mistral.
- Avec `RECORD_AUDIO=true`, les fichiers s'accumulent dans `output_voice/` sans
  purge automatique. À désactiver après le debug.
- Home Assistant met en cache l'audio TTS : une phrase identique peut être rejouée
  sans nouvel appel au serveur.
