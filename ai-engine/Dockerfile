# syntax=docker/dockerfile:1

FROM python:3.11-slim

# Setăm directorul de lucru în container
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends stockfish && rm -rf /var/lib/apt/lists/*
ENV STOCKFISH_PATH=/usr/games/stockfish

# Cache dependencies independently of code and datasets.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Expunem portul Flask (default)
EXPOSE 5050

# Pornim aplicația
CMD ["python", "serve.py", "--bind", "0.0.0.0:5050"]
