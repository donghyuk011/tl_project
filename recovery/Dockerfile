FROM python:3.12-slim
WORKDIR /srv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && mkdir /data && touch /data/incidents.sqlite \
    && chown -R 10003:10003 /data
COPY actions.py app.py .
USER 10003:10003
# A single worker serializes recovery across services. HTTP threads only enqueue events.
CMD ["gunicorn", "-b", "0.0.0.0:8080", "-w", "1", "--threads", "4", "app:create_app()"]
