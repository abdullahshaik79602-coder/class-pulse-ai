FROM python:3.12-slim

WORKDIR /app

COPY backend/requirements.txt /app/backend/requirements.txt
COPY backend/app.py /app/backend/app.py
COPY frontend /app/frontend

ENV HOST=0.0.0.0
ENV PORT=8000
ENV PYTHONUNBUFFERED=1

RUN mkdir -p /app/data

EXPOSE 8000

CMD ["python", "backend/app.py"]
