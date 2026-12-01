FROM python:3.12-slim

# Runtime libraries for opencv-python-headless (pulled in by babeldoc).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libglib2.0-0 \
        libxcb1 \
        libxext6 \
        libxrender1 \
        libsm6 \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --system --gid 1000 pdf2zh \
    && useradd --system --uid 1000 --gid 1000 --shell /usr/sbin/nologin pdf2zh

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir --require-hashes --no-deps -r requirements.txt

# Download the layout model, fonts, cmaps, and tiktoken data at build time.
# babeldoc verifies each file against a SHA3-256 embedded in the package,
# and baking the files in means a translation run reaches only Gemini.
# Only the asset directories are kept: warmup also creates the translation
# cache database, which must stay writable at run time.
RUN HOME=/opt/babeldoc-home babeldoc --warmup \
    && mkdir /opt/babeldoc-assets \
    && mv /opt/babeldoc-home/.cache/babeldoc/cmap \
          /opt/babeldoc-home/.cache/babeldoc/fonts \
          /opt/babeldoc-home/.cache/babeldoc/models \
          /opt/babeldoc-home/.cache/babeldoc/tiktoken \
          /opt/babeldoc-assets/ \
    && rm -rf /opt/babeldoc-home \
    && chmod -R a+rX /opt/babeldoc-assets

# pdf2zh and babeldoc write config and a translation cache under $HOME.
# Point HOME at /tmp so they land in the tmpfs that run.sh mounts under
# --read-only.
ENV HOME=/tmp

COPY entrypoint.sh link-assets.sh egress_proxy.py /app/
RUN chmod +x /app/entrypoint.sh /app/link-assets.sh \
    && mkdir -p /input /output /secrets \
    && chown pdf2zh:pdf2zh /output

USER pdf2zh

ENTRYPOINT ["/app/entrypoint.sh"]
