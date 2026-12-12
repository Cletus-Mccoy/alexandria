FROM python:3.12-slim
LABEL org.opencontainers.image.title="alexandria" \
      org.opencontainers.image.description="One searchable, secret-masked archive of every AI conversation, with an MCP server for agents" \
      org.opencontainers.image.source="https://github.com/Cletus-Mccoy/alexandria" \
      org.opencontainers.image.licenses="Apache-2.0"
RUN useradd --uid 10001 --create-home archive
WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY chat_archive ./chat_archive
RUN pip install --no-cache-dir . && mkdir -p /landing && chown archive /landing
USER archive
ENV CHAT_ARCHIVE_LANDING=/landing
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import socket; socket.create_connection(('127.0.0.1', 8000), 3)"
CMD ["alexandria", "serve-mcp", "--port", "8000"]
