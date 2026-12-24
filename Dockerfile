FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY requirements.txt requirements-dev.txt requirements-constraints.txt ./
RUN python -m pip install --no-cache-dir -r requirements-dev.txt

COPY config.py ./
COPY quant/ quant/
COPY scheduler/ scheduler/
COPY tools/ tools/
COPY tests/ tests/
COPY research/backtest/ research/backtest/

# Tests use disposable databases, fake credentials, and disabled outbound sockets.
# A failed release check prevents this image from becoming a deployment.
RUN python -m pip check
RUN python -m pytest tests --release-check -q

CMD ["python", "scheduler/main.py"]
