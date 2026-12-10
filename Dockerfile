FROM python:3.11-slim

WORKDIR /app
COPY night_watch ./night_watch

ENV HOST=0.0.0.0
ENV PORT=8080
ENV PYTHONUNBUFFERED=1

EXPOSE 8080
CMD ["python", "-m", "night_watch"]
