FROM python:3.11-slim

WORKDIR /app
COPY server/ /app/server/
COPY config.example.json /app/config.example.json

ENV AI_HUB_HOST=0.0.0.0 \
    AI_HUB_PORT=8780 \
    AI_HUB_DATA_DIR=/data \
    PYTHONUNBUFFERED=1

VOLUME ["/data"]
EXPOSE 8780

CMD ["python3", "-m", "server.main"]
