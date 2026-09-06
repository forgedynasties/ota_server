# Use the official Python 3.13 slim image
FROM python:3.13-slim

# Set the working directory in the container
WORKDIR /app

# Set environment variables
# Prevent Python from writing .pyc files and enable unbuffered logging
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# Install system dependencies if needed (none required for your current code)
# RUN apt-get update && apt-get install -y --no-install-recommends gcc

# Copy only the requirements first to leverage Docker cache
COPY requirements.txt .

# Install Python dependencies
RUN pip install --no-cache-dir -r requirements.txt

# Copy the application code
COPY app/ ./app
COPY templates/ ./templates
COPY static/ ./static
COPY ota-gen.py .

# Create the data directory to ensure permissions are correct
RUN mkdir -p /app/data

# Expose the port FastAPI runs on
EXPOSE 8000

# Command to run the application using uvicorn
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]