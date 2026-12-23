FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY src/ src/
COPY data/reference/villes.csv data/reference/villes.csv
COPY sql/historique_actualisations.sql sql/
USER 65532:65532
CMD ["python", "src/pipeline.py"]
