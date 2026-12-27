# The base image is fixed by its digest; no Python packages are used. `apk upgrade` takes the fixes the scan asks for.
FROM docker.io/library/python:3.14-alpine@sha256:9d944bbbe74e157fd2489f44c5217fdf29c5edde90a11f1a99626570ae0ce193
RUN apk upgrade --no-cache
WORKDIR /app
COPY app.py model.py tracing.py evaluate.py prompt.txt questions.json ./
RUN chmod -R a+rX /app
# HOST: in the container every address, so that the cluster reaches it.
ENV PYTHONDONTWRITEBYTECODE=1 HOST=0.0.0.0
USER 10001
CMD ["python3", "-u", "/app/app.py"]
