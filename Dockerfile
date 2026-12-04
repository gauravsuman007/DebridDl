FROM python:3.13-slim AS build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.13-slim
COPY --from=build /install /usr/local
WORKDIR /app
COPY debriddl ./debriddl
COPY LICENSE upstream.json ./
RUN mkdir -p /data /downloads && chown 1000:1000 /data /downloads
USER 1000:1000
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
VOLUME ["/data", "/downloads"]
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s CMD ["python", "-c", "import os,urllib.request;urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",8080)}/health',timeout=4)"]
CMD ["python", "-m", "debriddl"]
