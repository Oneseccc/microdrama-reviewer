FROM python:3.12-slim

# Static ffmpeg/ffprobe: a fraction of the size of the Debian package and its dependencies.
COPY --from=mwader/static-ffmpeg:7.1 /ffmpeg /ffprobe /usr/local/bin/
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_LINK_MODE=copy PYTHONUNBUFFERED=1 HF_HOME=/tmp/hf UV_NO_CACHE=1
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev

COPY app ./app
COPY web ./web
EXPOSE 8080
# The speech model (about 480 MB) is downloaded on first start, in the background, instead of being baked in:
# the data centre's link is far faster than the one the image is pushed over.
CMD ["uv", "run", "--no-dev", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
