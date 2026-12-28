# ── Stage 1: Builder ──────────────────────────────────────────────────────────
FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d AS builder

WORKDIR /build

# System deps needed to compile numpy / sentence-transformers
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        git \
    && rm -rf /var/lib/apt/lists/*

# The dependencies (torch among them) depend only on pyproject.toml, so they get a layer of their own (stub files stand in for the
# package and the board files the wheel force-includes): a change under src/
# no longer reinstalls them (card 8cfb008c; it took about 20 minutes per code change). A stub package lets pip resolve them.
# not the README here: a changed sentence would install every package again (it comes with the source below)
COPY pyproject.toml ./
# EXTRAS picks the optional dependencies. The default keeps the memory library's neural embedder (torch, about 9 GB); a server
# that only hosts the backlog and the board builds with --build-arg EXTRAS=hive (about 300 MB). See docs/HOSTING.md.
ARG EXTRAS=neural
RUN --mount=type=cache,target=/root/.cache/pip \
    touch README.md && mkdir -p src/total_recall && echo '__version__ = "0"' > src/total_recall/__init__.py && \
    mkdir -p tools/static tools/proposals && touch tools/memory_explorer.py tools/memory_explorer.html tools/board.html tools/vision.html tools/portfolio.html && \
    mkdir -p scripts skills/tr-harness skills/tr-groom && touch scripts/tr skills/tr-harness/SKILL.md skills/tr-groom/SKILL.md && \
    pip install --upgrade pip && \
    pip install --prefix=/deps \
        ".[${EXTRAS}]" \
        fastapi \
        httpx \
        uvicorn[standard] \
        watchdog

# Then the code itself: only the package, without touching the dependencies.
COPY README.md ./
COPY src/ ./src/
# The wheel carries the board (pyproject force-include), so the package build needs these files; the stubs above stood in for them.
COPY tools/memory_explorer.py tools/memory_explorer.html tools/board.html tools/vision.html tools/portfolio.html ./tools/
COPY tools/static/ ./tools/static/
COPY tools/proposals/ ./tools/proposals/
# tr-board and the squad skills are packaged too (pyproject force-include).
COPY scripts/tr ./scripts/tr
COPY skills/ ./skills/
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --prefix=/pkg --no-deps .


# ── Stage 2: Runtime ──────────────────────────────────────────────────────────
FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d AS runtime

# Non-root user for security
RUN addgroup --system hive && adduser --system --ingroup hive hive

WORKDIR /app

# The dependencies (large, cached while pyproject.toml is unchanged), then the package itself (small, changes with the code)
COPY --from=builder /deps /usr/local
COPY --from=builder /pkg /usr/local

# Copy the source (already installed, but keep for editable-style access)
COPY --from=builder /build/src ./src

# The Memory Explorer CLI (`python -m total_recall explore`) resolves
# memory_explorer.py two directories above the INSTALLED total_recall
# package — i.e. one level above site-packages (works out of the box for
# `pip install -e .`, where that happens to be the repo root; a built image
# never had any tools/ at all before this, so explorer crash-looped with
# "memory_explorer.py not found"). Compute that directory for real instead
# of guessing the Python version's path, and place only the two files the
# explorer needs there (everything else under tools/ stays excluded from
# the image — see .dockerignore).
COPY tools/memory_explorer.py tools/memory_explorer.html tools/board.html tools/vision.html tools/portfolio.html /tmp/explorer-tools/
# The Explorer's graph view loads /static/force-graph.min.js from tools/static/; without it the image answered 404 and the graph tab was empty.
COPY tools/static/ /tmp/explorer-tools/static/
COPY tools/proposals/ /tmp/explorer-tools/proposals/
RUN python3 -c "import sysconfig, shutil, pathlib; \
    repo_dir = pathlib.Path(sysconfig.get_path('purelib')).parent; \
    tools_dir = repo_dir / 'tools'; \
    tools_dir.mkdir(parents=True, exist_ok=True); \
    shutil.copy('/tmp/explorer-tools/memory_explorer.py', tools_dir); \
    shutil.copy('/tmp/explorer-tools/memory_explorer.html', tools_dir); \
    shutil.copy('/tmp/explorer-tools/board.html', tools_dir); \
    shutil.copy('/tmp/explorer-tools/vision.html', tools_dir); \
    shutil.copy('/tmp/explorer-tools/portfolio.html', tools_dir); \
    shutil.copytree('/tmp/explorer-tools/static', tools_dir / 'static', dirs_exist_ok=True); \
    shutil.copytree('/tmp/explorer-tools/proposals', tools_dir / 'proposals', dirs_exist_ok=True); \
    print('Explorer files placed at', tools_dir)" && \
    rm -rf /tmp/explorer-tools

# Data directory — mount a Docker volume here for persistence
RUN mkdir -p /data && chown hive:hive /data

# Pre-download the default embedding model into the image so the first
# container start doesn't need internet access.
# Override with TOTAL_RECALL_MODEL env var at runtime.
RUN python -c "from sentence_transformers import SentenceTransformer; \
               SentenceTransformer('all-MiniLM-L6-v2')" || true

USER hive

# ── Environment defaults (override at runtime) ────────────────────────────────
ENV TOTAL_RECALL_DB=/data/total_recall.db \
    TOTAL_RECALL_BG_SLEEP=1 \
    HIVE_SECRET="" \
    HIVE_READ_TOKEN="" \
    HIVE_ADMIN_TOKEN="" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"

# ── Entrypoint ────────────────────────────────────────────────────────────────
# Runs the hive-server.  All config via environment variables.
CMD ["python", "-m", "total_recall", "hive-server", \
     "--db", "/data/total_recall.db", \
     "--host", "0.0.0.0", \
     "--port", "8000", \
     "--no-browser"]
