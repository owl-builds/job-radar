FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY pyproject.toml main.py config.example.yaml .env.example ./
COPY job_radar ./job_radar
COPY profiles ./profiles

RUN mkdir -p /app/data /app/output /app/logs
ENV JOB_RADAR_DB_PATH=/app/data/vacancies.db

EXPOSE 8080

CMD ["python", "main.py", "--web", "--host", "0.0.0.0", "--port", "8080"]
