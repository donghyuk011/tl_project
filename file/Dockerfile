FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY file_api.py .

# root가 아닌 전용 계정 + 저장 폴더 권한
RUN useradd -r -u 10002 fileuser && mkdir -p /data && chown fileuser /data
USER fileuser

EXPOSE 5000
CMD ["gunicorn", "-b", "0.0.0.0:5000", "-w", "1", "--threads", "8", \
     "--timeout", "120", "--access-logfile", "-", "file_api:app"]
