FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .

# root가 아닌 전용 계정으로 실행
RUN useradd -r -u 10001 appuser
USER appuser

EXPOSE 5000

# 워커 1개 + 스레드: 메트릭과 장애 유발 상태를 한 프로세스에서 관리하기 위함
CMD ["gunicorn", "-b", "0.0.0.0:5000", "-w", "1", "--threads", "8", \
     "--timeout", "60", "--access-logfile", "-", "app:app"]
