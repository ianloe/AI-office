FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/libs:/app

RUN pip install --no-cache-dir fastapi "uvicorn[standard]" pydantic pydantic-settings httpx redis "psycopg[binary]" pyyaml structlog prometheus-client jinja2 markdown

COPY libs ./libs
COPY services/__init__.py ./services/__init__.py
COPY services/dashboard ./services/dashboard
COPY config ./config
COPY docs/agents ./docs/agents
COPY docs/assets ./docs/assets

EXPOSE 8000
CMD ["uvicorn", "services.dashboard.app:app", "--host", "0.0.0.0", "--port", "8000"]
