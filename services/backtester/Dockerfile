# Build from the repository root so libs/shared is in the context:
#   docker build -f services/backtester/Dockerfile -t backtester-service .
FROM python:3.12-slim

WORKDIR /srv
COPY libs/shared /srv/libs/shared
COPY services/backtester /srv/service

RUN pip install --no-cache-dir /srv/libs/shared /srv/service

EXPOSE 8007
CMD ["uvicorn", "backtester_service.main:app", "--host", "0.0.0.0", "--port", "8007"]
