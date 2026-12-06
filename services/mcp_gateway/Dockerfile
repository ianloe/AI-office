FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/libs:/app

COPY pyproject.toml .
RUN pip install --no-cache-dir fastapi "uvicorn[standard]" pydantic pydantic-settings httpx redis "psycopg[binary]" pyyaml structlog prometheus-client

COPY libs ./libs
COPY services/__init__.py ./services/__init__.py
COPY services/mcp_gateway ./services/mcp_gateway
COPY config ./config

EXPOSE 8001
CMD ["uvicorn", "services.mcp_gateway.app:app", "--host", "0.0.0.0", "--port", "8001"]
