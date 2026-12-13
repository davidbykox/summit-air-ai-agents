# https://docs.astral.sh/uv/guides/integration/docker/
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.12.17 /uv /uvx /bin/

WORKDIR /app
ENV UV_NO_DEV=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1 \
    PATH=/app/.venv/bin:$PATH

# Dependencies first, so a code change does not reinstall them.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked

COPY booking_core booking_core
COPY scripts scripts
COPY reactivation reactivation
COPY voice_line voice_line
COPY n8n_edition n8n_edition
COPY clients clients
COPY server.py settings.yaml ./

EXPOSE 8000
# One worker only: the locks that stop double bookings live in this process.
CMD ["uvicorn", "server:app_from_env", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
