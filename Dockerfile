FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8080 \
    DATA_DIR=/tmp/invoice-data

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY invoice_extractor ./invoice_extractor
COPY web ./web

# Run as an unprivileged user.
RUN useradd --create-home --uid 10001 app
USER app

EXPOSE 8080
# The API key comes from the hosting platform's secret settings (GEMINI_API_KEY),
# never from a file baked into the image.
# Proxy headers are handled by the app itself (TRUSTED_PROXY_HOPS), so that visitors
# can't fake their IP address to get around the rate limit.
CMD ["sh", "-c", "uvicorn web.app:app --host 0.0.0.0 --port ${PORT} --no-proxy-headers --no-server-header"]
