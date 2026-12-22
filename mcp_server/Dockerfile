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
RUN uv sync --locked --no-dev --package claimsense-mcp \
    && groupadd --system --gid 10001 claimsense \
    && useradd --system --uid 10001 --gid claimsense --home-dir /srv --no-create-home claimsense \
    && mkdir -p /simulator \
    && chown claimsense:claimsense /simulator
COPY mcp_server ./mcp_server
COPY backend/app ./backend/app
COPY db ./db
USER 10001:10001
EXPOSE 8001
CMD ["python", "-m", "uvicorn", "mcp_server.server:app", "--host", "0.0.0.0", "--port", "8001", "--lifespan", "on"]
