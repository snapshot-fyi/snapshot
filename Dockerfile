FROM python:3.12-slim
WORKDIR /app
COPY server.py sources.py cloud.py index.html ./
ENV HOST=0.0.0.0 PORT=8080 PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python3", "server.py"]
