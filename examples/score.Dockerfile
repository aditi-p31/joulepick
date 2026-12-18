# Build in a disposable Linux VM using only the source tree. See docs/repeats.md.
FROM python:3.11-bookworm
WORKDIR /opt/joulepick
COPY README.md LICENSE pyproject.toml ./
COPY src ./src
RUN python -m pip install --no-cache-dir . && mkdir /opt/seed && chown 10001:10001 /opt/seed
USER 10001:10001
ENV HOME=/opt/seed PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
# Populate EvalPlus's dataset and reference caches while online. The run is never mounted here.
RUN python -c 'from joulepick.scoring import Scorer; from joulepick.tasks import P1_DATASET_HASH as expected; scorer = Scorer(); assert all(scorer.dataset(ds)[2] == h for ds, h in expected.items())' \
    && chmod -R a+rX /opt/seed
ENV HOME=/tmp/worker
CMD ["sh", "-ec", "mkdir -p \"$HOME\" && cp -R /opt/seed/. \"$HOME\" && exec joulepick repeat-score /inputs --out /results/verdicts.json --execute-in-isolation"]
