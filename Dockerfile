FROM python:3.12-slim AS dependencies
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY pyproject.toml ./
RUN python -c "import tomllib; p=tomllib.load(open('pyproject.toml','rb'))['project']; print('\\n'.join(p['dependencies']))" > /tmp/base.txt \
    && python -c "import tomllib; p=tomllib.load(open('pyproject.toml','rb'))['project']; print('\\n'.join(p['optional-dependencies']['engines']))" > /tmp/engines.txt \
    && pip install --no-cache-dir -r /tmp/base.txt

FROM dependencies AS worker-dependencies
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir torch==2.16.0 torchvision==0.29.2 --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir -r /tmp/engines.txt

FROM dependencies AS api
COPY datasheet_parser ./datasheet_parser
RUN pip install --no-cache-dir --no-deps .
CMD ["uvicorn", "datasheet_parser.api:app", "--host", "0.0.0.0", "--port", "8000"]

FROM worker-dependencies AS worker
COPY datasheet_parser ./datasheet_parser
RUN pip install --no-cache-dir --no-deps .
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*
