FROM python:3.12-slim
RUN pip install --no-cache-dir fastapi "uvicorn[standard]" requests
WORKDIR /app
COPY app.py .
COPY static ./static
EXPOSE 8080
CMD ["python", "-u", "app.py"]
