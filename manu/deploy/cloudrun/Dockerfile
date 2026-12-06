# Manu on Cloud Run: one container serves the worker app and the console on $PORT.
# Built from the staging folder that deploy/cloudrun/stage.py makes (Manu + plant_helper + input side by side).
FROM python:3.14-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PLANT_PARENT=/app
WORKDIR /app
COPY deploy/cloudrun/requirements.txt /tmp/req.txt
RUN pip install --no-cache-dir -r /tmp/req.txt
COPY . /app
# The database was built on Windows: point its file paths at /app
RUN python deploy/cloudrun/fix_paths.py
CMD ["python", "cloud_run.py"]
