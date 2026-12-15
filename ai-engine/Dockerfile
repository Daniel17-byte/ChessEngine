# syntax=docker/dockerfile:1

FROM python:3.11-slim AS native-build
WORKDIR /build
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev
RUN pip install --no-cache-dir setuptools Cython numpy
COPY setup_cython.py .
COPY fastgame/*.pyx fastgame/*.pxd fastgame/tactics.py ./fastgame/
RUN CHESS_PORTABLE_BUILD=1 python setup_cython.py build_ext --inplace -j 2

FROM python:3.11-slim

# Setăm directorul de lucru în container
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends stockfish && rm -rf /var/lib/apt/lists/*
ENV STOCKFISH_PATH=/usr/games/stockfish
ENV CHESS_OUTPUT_ROOT=/app CHESS_PUZZLES_DIR=/app/training-data

# Cache dependencies independently of code and datasets.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
COPY --from=native-build /build/fastgame/*.so /app/fastgame/
RUN python -c "from fastgame import search, board_encode, game_core, game_eval, fast_training_loop"

# Expunem portul Flask (default)
EXPOSE 5050

# Pornim aplicația
CMD ["python", "serve.py", "--bind", "0.0.0.0:5050"]
