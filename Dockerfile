FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY gaia ./gaia
COPY apollo ./apollo
COPY milo ./milo

USER nobody
EXPOSE 8080 8081 8082
CMD ["python", "-m", "gaia"]
