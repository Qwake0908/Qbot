# syntax=docker/dockerfile:1
ARG ASTRBOT_IMAGE=docker.io/soulter/astrbot:v4.30.5
FROM ${ASTRBOT_IMAGE}
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/qbot/browsers \
    QBOT_KATEX_DIR=/opt/qbot/katex/dist

# Allow an npm registry mirror. Always verify the upstream tarball before extraction.
ARG NPM_REGISTRY=https://registry.npmjs.org
RUN python - <<'PY'
import base64
import hashlib
import io
import os
import tarfile
import urllib.request
from pathlib import Path

url = os.environ["NPM_REGISTRY"].rstrip("/") + "/katex/-/katex-0.19.1.tgz"
with urllib.request.urlopen(url, timeout=60) as response:
    data = response.read()
expected = "jG8uKntjSEcm2EpQOh0XturpPuuC9r3Sq5HLHdsFdWZT27E672SF19QEi+of0/YeOy15lDgRhKvr5614uRrEfA=="
if hashlib.sha512(data).digest() != base64.b64decode(expected):
    raise ValueError("KaTeX integrity check failed")
target = Path(os.environ["QBOT_KATEX_DIR"]).parent
with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
    for member in archive:
        name = Path(member.name).relative_to("package")
        if not member.isfile() or not (
            str(name) in {"LICENSE", "dist/katex.min.js", "dist/katex.min.css"}
            or name.match("dist/fonts/*.woff2")
        ):
            continue
        dest = target / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(archive.extractfile(member).read())
PY

RUN python -m pip install --no-cache-dir playwright==1.66.0 \
    && python -m playwright install --with-deps --only-shell chromium \
    && chmod -R a+rX /opt/qbot \
    && rm -rf /var/lib/apt/lists/*
