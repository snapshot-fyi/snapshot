FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt embed.py ./
# the model is fetched and quantised at build time, so the running app never calls Hugging Face
RUN pip install --no-cache-dir -r requirements.txt && python3 embed.py --fetch && rm -rf /root/.cache
COPY server.py analytics.py blocklist.py memory.py offsite.py preview.py sources.py schema.py store.py tracker.py signature.py cloud.py rawlog.py index.html manifest.webmanifest ./
COPY icons/*.png icons/*.svg ./icons/
COPY fonts/InterTight.ttf fonts/OFL.txt ./fonts/
ENV HOST=0.0.0.0 PORT=8080 PYTHONUNBUFFERED=1 HF_HUB_OFFLINE=1
EXPOSE 8080
CMD ["python3", "server.py"]
