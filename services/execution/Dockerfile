# Build from the repository root so libs/shared is in the context:
#   docker build -f services/execution/Dockerfile -t execution-service .
FROM python:3.12-slim

WORKDIR /srv
COPY libs/shared /srv/libs/shared
COPY services/execution /srv/service

RUN pip install --no-cache-dir /srv/libs/shared /srv/service

EXPOSE 8008
CMD ["uvicorn", "execution_service.main:app", "--host", "0.0.0.0", "--port", "8008"]
