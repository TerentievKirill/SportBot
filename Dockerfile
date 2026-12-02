FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/playwright

WORKDIR /app
COPY experiments/bookmakers/requirements.txt /tmp/bookmaker-requirements.txt
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir -r /tmp/bookmaker-requirements.txt tzdata \
    && python -m playwright install --with-deps chromium \
    && chmod -R a+rX /opt/playwright

COPY bookmaker_bot.py /app/
COPY experiments/bookmakers/periodic.py experiments/bookmakers/browser_collect.py experiments/bookmakers/replay.py experiments/bookmakers/collect_olimpbet.py experiments/bookmakers/collect_1xbet.py experiments/bookmakers/collect_winline.py /app/experiments/bookmakers/
COPY experiments/bookmakers/fixtures/periodic-pages.json experiments/bookmakers/fixtures/periodic-leagues.json experiments/bookmakers/fixtures/experiment-snapshot.json.gz /app/experiments/bookmakers/fixtures/
RUN groupadd --system --gid 10001 sportbot \
    && useradd --system --uid 10001 --gid sportbot --create-home sportbot \
    && mkdir -p /app/experiments/bookmakers/data /app/experiments/bookmakers/outputs \
    && chown -R sportbot:sportbot /app
USER sportbot
CMD ["python", "bookmaker_bot.py"]
