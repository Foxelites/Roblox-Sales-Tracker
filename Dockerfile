FROM python:3.12-slim

WORKDIR /app

COPY config.py db.py notifier.py roblox_client.py tracker.py ./

RUN mkdir -p /app/data

ENV PYTHONUNBUFFERED=1
ENV DB_PATH=/app/data/sales.db

CMD ["python", "tracker.py"]
