FROM python:3.12-slim
WORKDIR /app
COPY . .
ENV PORT=8002 APP_DB_PATH=/data/app.db
EXPOSE 8002
CMD ["python","server.py"]
