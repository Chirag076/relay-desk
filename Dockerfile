FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py store.py stripe_history.py ./
COPY static ./static
ENV BIND=0.0.0.0 PYTHONUNBUFFERED=1
CMD ["python", "app.py"]
