# Recipe for the Python container: Python, the pinned packages and the project code.
FROM python:3.11-slim

# Show output straight away, and don't write .pyc files.
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# Packages first: Docker reuses this slow step until requirements.txt changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Only the folders the code needs. Secrets and data are never copied in.
COPY src/ src/
COPY scripts/ scripts/
COPY sql/ sql/
COPY tests/ tests/

# Run as an ordinary user, not as root (the container's admin).
RUN useradd --create-home riskdesk
USER riskdesk

# What runs when no other command is given: the tests.
CMD ["python", "-m", "pytest", "tests", "-p", "no:cacheprovider"]
