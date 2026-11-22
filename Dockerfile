FROM pytorch/pytorch:2.4.1-cuda12.4-cudnn9-runtime

WORKDIR /app

# System dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gdal-bin git libgl1 libglib2.0-0 nodejs \
    && rm -rf /var/lib/apt/lists/*

# Python dependencies
COPY requirements.txt .
COPY requirements-models.txt .
RUN pip install --no-cache-dir -r requirements.txt -r requirements-models.txt

# Grid dependency is separate so adding it keeps the large model layer cached.
COPY requirements-grid.txt .
RUN pip install --no-cache-dir -r requirements-grid.txt

# Make is also used by the operation contract tests inside the check service.
RUN apt-get update && apt-get install -y --no-install-recommends make \
    && rm -rf /var/lib/apt/lists/*

# Copy project
COPY . /app

ENV MPLBACKEND=Agg \
    HF_HOME=/app/sandbox/models/huggingface \
    YOLO_CONFIG_DIR=/app/sandbox/models/ultralytics

# Default command
CMD ["python", "-m", "salabret", "--help"]
