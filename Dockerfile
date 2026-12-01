FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# The collectors use the standard library; Groq is required for AI experiments.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY scripts/ ./scripts/
COPY config/ ./config/
COPY tests/ ./tests/

# All persistent data is mounted from the host at runtime.
RUN mkdir -p /app/data /app/outputs \
    && groupadd --system --gid 10001 sportbot \
    && useradd --system --uid 10001 --gid sportbot --home-dir /app sportbot \
    && chown -R sportbot:sportbot /app

USER sportbot

# One-shot CLI container; choose another command via `docker compose run`.
CMD ["python", "scripts/catalog.py", "stats"]
