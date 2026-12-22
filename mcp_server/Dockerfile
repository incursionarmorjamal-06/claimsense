FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /srv
COPY mcp_server/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --system --gid 10001 claimsense \
    && useradd --system --uid 10001 --gid claimsense --home-dir /srv --no-create-home claimsense \
    && mkdir -p /simulator \
    && chown claimsense:claimsense /simulator
COPY mcp_server ./mcp_server
COPY api/app ./api/app
COPY db ./db
USER 10001:10001
EXPOSE 8001
CMD ["python", "-m", "uvicorn", "mcp_server.server:app", "--host", "0.0.0.0", "--port", "8001", "--lifespan", "on"]
