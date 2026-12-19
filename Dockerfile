FROM python:3.12-slim
RUN pip install --no-cache-dir fastapi "uvicorn[standard]" requests
WORKDIR /app
COPY app.py .
COPY static ./static
EXPOSE 8080
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]
