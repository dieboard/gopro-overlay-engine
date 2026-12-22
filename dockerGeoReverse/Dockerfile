# Runs bin/gopro-to-csv.py against the Photon container (see docker-compose.yml).
# Self-contained: only Python and the project's requirements, no CUDA/ffmpeg needed to read a GPX file.
FROM python:3.11-slim

# pycairo (in requirements.txt) is built from source
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential pkg-config libcairo2-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
# geotiler still imports pkg_resources, which setuptools 81+ no longer has
RUN pip install --no-cache-dir -r requirements.txt tqdm "setuptools<81"

COPY gopro_overlay gopro_overlay
COPY bin bin
ENV PYTHONPATH=/app
