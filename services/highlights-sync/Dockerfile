FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY highlights_sync ./highlights_sync

ENTRYPOINT ["python", "-m", "highlights_sync"]
CMD ["run"]
