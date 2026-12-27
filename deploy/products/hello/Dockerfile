FROM docker.io/library/python:3.14-alpine
RUN apk upgrade --no-cache
RUN pip install --no-cache-dir "psycopg[binary]==3.3.2"
COPY app.py /app.py
USER 10001
# good, never, wrong or changes: see app.py
ARG HELLO_IS=good
ENV HELLO_IS=$HELLO_IS
CMD ["python3", "-u", "/app.py"]
