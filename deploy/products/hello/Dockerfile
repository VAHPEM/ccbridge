FROM docker.io/library/python:3.14-alpine
RUN apk upgrade --no-cache
RUN pip install --no-cache-dir "psycopg[binary]==3.3.2"
COPY app.py /app.py
USER 10001
CMD ["python3", "-u", "/app.py"]
