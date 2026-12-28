FROM python:3.12-slim-trixie AS base
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /bin/
ENV UV_LINK_MODE=copy UV_NO_CACHE=1 PATH="/srv/.venv/bin:$PATH" PYTHONUNBUFFERED=1
WORKDIR /srv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
# The embedding model (67 MB, MIT license), pinned to one revision. Nothing is downloaded at run time.
ENV EMBEDDING_MODEL_PATH=/srv/embedding-model
RUN hf download Qdrant/bge-small-en-v1.5-onnx-Q --revision aa8f8b060edb00e03bfdd08813a2949946c8ba55 \
    --local-dir $EMBEDDING_MODEL_PATH --quiet && rm -rf ~/.cache/huggingface
COPY src ./src
COPY migrations ./migrations
COPY policy ./policy
COPY alembic.ini ./
RUN uv sync --locked --no-dev

FROM base AS test
RUN uv sync --locked
COPY . .
CMD ["pytest"]

FROM base AS service
RUN useradd --no-create-home service
USER service
