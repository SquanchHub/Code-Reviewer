FROM python:3.12-slim

WORKDIR /app

# System deps for asyncmy (MySQL C extension) and cryptography (for python-jose).
# git is for shallow-cloning course repositories (docs/design-rag.md §8.2).
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    default-libmysqlclient-dev \
    pkg-config \
    git \
    && rm -rf /var/lib/apt/lists/*

# Tokenizers baked into the image (docs/design-rag.md §8.5, §7 step 5), pinned
# by Hugging Face revision and checksum. They live outside /app because dev
# bind-mounts ./backend over /app.
ADD --checksum=sha256:be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037 \
    https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/1110a243fdf4706b3f48f1d95db1a4f5529b4d41/tokenizer.json \
    /opt/tokenizers/sentence-transformers/all-MiniLM-L6-v2/tokenizer.json
ADD --checksum=sha256:f7c9b2dba4a296b1aa76c16a34b8225c0c118978400d4bb66bff0902d702f5b8 \
    https://huggingface.co/Alibaba-NLP/gte-Qwen2-1.5B-instruct/resolve/a9af15a6372d7d6b25e9fb07c2ccb9e1fe645644/tokenizer.json \
    /opt/tokenizers/Alibaba-NLP/gte-Qwen2-1.5B-instruct/tokenizer.json
ADD --checksum=sha256:c0382117ea329cdf097041132f6d735924b697924d6f6fc3945713e96ce87539 \
    https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct/resolve/989aa7980e4cf806f80c7fef2b1adb7bc71aa306/tokenizer.json \
    /opt/tokenizers/Qwen/Qwen2.5-1.5B-Instruct/tokenizer.json

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8000
