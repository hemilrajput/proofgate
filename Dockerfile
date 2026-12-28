# ProofGate Phase 5 — multi-stage slim Python 3.12 production container.
#
# Stage 1: builder — installs runtime deps into /install (keeps the final image lean).
# Stage 2: runtime — slim python:3.12-slim with only the installed packages.
#
# Build:   docker build -t proofgate:latest .
# Run:     docker run -p 8000:8000 -e DATABASE_URL=... -e REDIS_URL=... proofgate:latest

FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UV_COMPILE_BYTECODE=1

WORKDIR /build

# System build deps for psycopg (libpq); removed in the runtime stage.
RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# README.md is required by the pyproject metadata; the build fails without it.
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY config ./config

# Install the proofgate package + runtime deps into an isolated prefix so the
# runtime image has proofgate on PYTHONPATH (/install/lib/python3.12/site-packages).
RUN pip install --prefix /install \
    ".[api,ledger]" httpx

# ---------------------------------------------------------------- #
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/install/bin:${PATH}" \
    PYTHONPATH="/install/lib/python3.12/site-packages"

# Runtime-only system lib (libpq5); no compiler, no dev headers.
RUN apt-get update && apt-get install -y --no-install-recommends libpq5 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY --from=builder /install /install
COPY src ./src
COPY config ./config

EXPOSE 8000

# Non-root runtime user.
RUN useradd --create-home --shell /bin/bash proofgate && chown -R proofgate:proofgate /app
USER proofgate

CMD ["uvicorn", "proofgate.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
