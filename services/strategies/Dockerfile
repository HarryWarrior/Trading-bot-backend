# Build from the repository root so libs/shared is in the context:
#   docker build -f services/strategies/Dockerfile -t strategies-service .
FROM python:3.12-slim

WORKDIR /srv
COPY libs/shared /srv/libs/shared
COPY services/strategies /srv/service

RUN pip install --no-cache-dir /srv/libs/shared /srv/service

EXPOSE 8000
CMD ["uvicorn", "strategies_service.main:app", "--host", "0.0.0.0", "--port", "8000"]
