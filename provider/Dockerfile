FROM docker.m.daocloud.io/library/python@sha256:646fb0bca3dd3ea1bcc6feb72c17ed16eed6e10cffc732fcc1478bd3e7f02d7b
WORKDIR /app
COPY provider/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt && pip freeze > /app/installed-versions.txt
COPY provider/mcp-requirements.lock /app/mcp-requirements.lock
RUN python -m venv /opt/mcp-venv && pip download --only-binary=:all: --require-hashes -r /app/mcp-requirements.lock -d /tmp/mcp-wheels --index-url https://pypi.org/simple && /opt/mcp-venv/bin/pip install --no-index --find-links=/tmp/mcp-wheels --require-hashes -r /app/mcp-requirements.lock && rm -rf /tmp/mcp-wheels
COPY provider /app/provider
COPY validation/p0/workload /app/provider/workload
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PROVIDER_DATA=/data
CMD ["python", "-m", "uvicorn", "provider.api:app", "--host", "127.0.0.1", "--port", "18100", "--no-access-log"]
