# ==========================================
# Stage 1: Build Mission Control frontend
# ==========================================
FROM node:22-slim AS frontend-builder

WORKDIR /app/frontend

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
RUN npm run build

# ==========================================
# Stage 2: Python 3.13 backend + static UI
# ==========================================
FROM python:3.13-slim AS runtime

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Install Python dependencies
COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

# Copy backend code
COPY main.py server.py ./
COPY src/ ./src/

# Copy compiled React/Vite bundle from Stage 1
COPY --from=frontend-builder /app/frontend/dist ./frontend/dist

# Ensure persistent runtime directories exist
RUN mkdir -p /app/output /app/.cache

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)" || exit 1

# Must bind to 0.0.0.0 and stay at 1 worker because RUNS state is in-memory
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]