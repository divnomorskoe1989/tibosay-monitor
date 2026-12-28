FROM python:3.13-slim
WORKDIR /app
COPY scheduler/dispatch.py /app/dispatch.py
USER 65534:65534
CMD ["python", "-I", "-B", "-u", "/app/dispatch.py"]
