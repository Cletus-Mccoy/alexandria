FROM python:3.12-slim
RUN useradd --uid 10001 --create-home archive
WORKDIR /app
COPY pyproject.toml README.md ./
COPY chat_archive ./chat_archive
RUN pip install --no-cache-dir . && mkdir -p /landing && chown archive /landing
USER archive
ENV CHAT_ARCHIVE_LANDING=/landing
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import socket; socket.create_connection(('127.0.0.1', 8000), 3)"
CMD ["chat-archive", "serve-mcp", "--port", "8000"]
