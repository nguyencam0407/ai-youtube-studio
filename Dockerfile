FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 HOST=0.0.0.0 STUDIO_NO_ENV_FILE=1 TRUST_PROXY=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd -m app && mkdir -p /app/media /app/data && chown -R app /app
USER app
EXPOSE 8765
CMD ["python", "-m", "studio"]
