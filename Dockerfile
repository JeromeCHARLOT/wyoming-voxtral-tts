FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --root-user-action=ignore --only-binary=:all: -r requirements.txt

COPY wyoming_voxtral_tts.py healthcheck.py ./

EXPOSE 10200

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s CMD ["python", "healthcheck.py"]

ENTRYPOINT ["python", "wyoming_voxtral_tts.py"]
