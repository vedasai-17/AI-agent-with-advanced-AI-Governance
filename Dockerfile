FROM python:3.12-slim AS dependencies
ENV PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 DATA_DIR=/tmp/custodian
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN useradd --uid 10001 --create-home custodian

FROM dependencies AS core
COPY ap ap
COPY policy policy
COPY prompts prompts
COPY tooling tooling
USER 10001
CMD ["uvicorn","ap.api:app","--host","0.0.0.0","--port","8000"]

FROM core AS identity
USER root
RUN pip install --no-cache-dir "spiffe==0.4.0"
USER 10001

FROM core AS ocr
USER root
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng poppler-utils && rm -rf /var/lib/apt/lists/*
USER 10001
CMD ["uvicorn","ap.runner:app","--host","0.0.0.0","--port","8000"]

FROM core AS governed
USER root
COPY infra/governed-requirements.txt .
RUN pip install --no-cache-dir -r governed-requirements.txt
USER 10001

FROM dependencies AS lifecycle-dependencies
COPY infra/lifecycle-requirements.txt .
RUN pip install --no-cache-dir "spiffe==0.4.0" -r lifecycle-requirements.txt

FROM lifecycle-dependencies AS lifecycle
COPY ap ap
COPY policy policy
COPY prompts prompts
COPY tooling tooling
USER 10001
CMD ["uvicorn","ap.api:app","--host","0.0.0.0","--port","8000"]

FROM lifecycle-dependencies AS operations-dependencies
RUN pip install --no-cache-dir "langfuse==3.15.0"

FROM operations-dependencies AS operations
COPY ap ap
COPY policy policy
COPY prompts prompts
COPY tooling tooling
USER 10001
CMD ["uvicorn","ap.api:app","--host","0.0.0.0","--port","8000"]

FROM lifecycle-dependencies AS lifecycle-evaluation-dependencies
RUN pip install --no-cache-dir "deepeval==4.3.6"

FROM lifecycle-evaluation-dependencies AS lifecycle-evaluator
COPY ap ap
COPY policy policy
COPY prompts prompts
COPY tooling tooling
USER 10001

FROM governed AS evaluator
USER root
RUN pip install --no-cache-dir "deepeval>=4.0,<5"
USER 10001
