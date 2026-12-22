FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/srv/.venv/bin:$PATH"
WORKDIR /srv
COPY --from=ghcr.io/astral-sh/uv:0.7.20 /uv /uvx /bin/
COPY pyproject.toml uv.lock ./
COPY backend/pyproject.toml backend/pyproject.toml
COPY mcp_server/pyproject.toml mcp_server/pyproject.toml
RUN uv sync --locked --no-dev --package claimsense-backend \
    && groupadd --system --gid 10001 claimsense \
    && useradd --system --uid 10001 --gid claimsense --home-dir /srv --no-create-home claimsense \
    && mkdir -p /runtime-data \
    && chown claimsense:claimsense /runtime-data
COPY backend ./backend
COPY db ./db
COPY scripts ./scripts
USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
