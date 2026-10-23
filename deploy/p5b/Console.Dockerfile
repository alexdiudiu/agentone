FROM agentone-provider-lab:4a2271586c73a718
COPY console /app/console
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
CMD ["python", "-m", "uvicorn", "console.app:app", "--host", "192.168.12.215", "--port", "18180", "--no-access-log"]
