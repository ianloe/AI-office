FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH=/app/libs:/app

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN pip install --no-cache-dir uv==0.5.14 \
    && uv sync --frozen --no-dev \
    && useradd --create-home --shell /usr/sbin/nologin tsuser

COPY libs ./libs
COPY services/__init__.py ./services/__init__.py
COPY services/dashboard ./services/dashboard
COPY config ./config
COPY docs/agents ./docs/agents
COPY docs/assets ./docs/assets

RUN chown -R tsuser:tsuser /app /opt/venv
USER tsuser

EXPOSE 8000
CMD ["uvicorn", "services.dashboard.app:app", "--host", "0.0.0.0", "--port", "8000"]
