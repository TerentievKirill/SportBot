FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Asia/Almaty \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

# Browser automation dependencies used by the existing bookmaker collector.
RUN pip install --no-cache-dir playwright==1.56.0 tzdata==2026.6 \
    && playwright install --with-deps chromium \
    && chmod -R a+rX /ms-playwright

COPY experiments/bookmakers/ /app/experiments/bookmakers/
COPY experiments/virtual_betting/ /app/experiments/virtual_betting/
COPY scripts/ /app/scripts/
COPY config/ /app/config/
COPY requirements.txt /app/requirements.txt

RUN mkdir -p /app/data /app/outputs \
    && groupadd --system --gid 10001 sportbot \
    && useradd --system --uid 10001 --gid sportbot --home-dir /app sportbot \
    && chown -R sportbot:sportbot /app

ENV PYTHONPATH=/app/experiments/virtual_betting:/app/experiments/bookmakers:/app/scripts

USER sportbot
CMD ["python", "/app/experiments/virtual_betting/bot.py"]
