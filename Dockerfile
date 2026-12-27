FROM python:3.12-slim-trixie AS base
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /bin/
ENV UV_LINK_MODE=copy PATH="/srv/.venv/bin:$PATH" PYTHONUNBUFFERED=1
WORKDIR /srv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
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
