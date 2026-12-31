FROM docker.io/library/node:22.22.1-bookworm-slim@sha256:4f77a690f2f8946ab16fe1e791a3ac0667ae1c3575c3e4d0d4589e9ed5bfaf3d AS fpd
WORKDIR /fpd
COPY fpd/package.json fpd/package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund
# The Python scheduler needs the IDs, not the entire classifier in memory.
RUN node -e 'const bank=require("./node_modules/lmfpd/data/unified_bank.json"); console.log(JSON.stringify(bank.models.map(m=>m.id)))' > reference_ids.json

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 helper \
    && useradd --uid 10001 --gid helper --no-create-home helper \
    && mkdir /data && chown helper:helper /data
COPY --from=fpd /usr/local/bin/node /usr/local/bin/node
COPY --from=fpd /usr/local/LICENSE ./LICENSES/node.txt
COPY --from=fpd /fpd ./fpd
RUN node ./fpd/node_modules/lmfpd/bin/fpd.js --help --no-update-check > /dev/null
COPY --chown=helper:helper helper ./helper
COPY --chown=helper:helper docs/upstream-baseline.json ./docs/upstream-baseline.json
COPY --chown=helper:helper ui ./ui
COPY --chown=helper:helper LICENSES ./LICENSES
COPY --chown=helper:helper THIRD_PARTY_NOTICES.md ./
USER 10001:10001
EXPOSE 8080
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/_helper/healthz', timeout=3)"
CMD ["python", "-m", "helper"]
