# Build from the repository root so libs/shared is in the context:
#   docker build -f services/audit/Dockerfile -t audit-service .
FROM python:3.12-slim

WORKDIR /srv
COPY libs/shared /srv/libs/shared
COPY services/audit /srv/service

RUN pip install --no-cache-dir /srv/libs/shared /srv/service

EXPOSE 8000
CMD ["uvicorn", "audit_service.main:app", "--host", "0.0.0.0", "--port", "8000"]
