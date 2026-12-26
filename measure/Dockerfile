FROM debian:stable
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl gcc git golang libc6-dev make nodejs npm postgresql python3 python3-venv rsync
RUN git clone -q --depth 1 --branch 8.3.0 https://github.com/pallets/click /src/click \
 && python3 -m venv /src/venv && /src/venv/bin/pip install -q 'pytest<9' /src/click \
 && git clone -q --depth 1 --branch v1.6.0 https://github.com/google/uuid /src/uuid \
 && mkdir -p /src/web /src/js && cd /src/js && npm init -y >/dev/null && npm install --silent jest@30 \
 && cd /src/web && npm init -y >/dev/null && npm install --silent vite@7 lodash-es
COPY measure.py /measure.py
CMD ["python3", "/measure.py"]
