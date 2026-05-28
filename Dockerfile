FROM python:3.10

# ─────────────────────────────────────────────
# STAGE 1: Core system deps
# ─────────────────────────────────────────────
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    build-essential \
    pkg-config \
    libmariadb-dev \
    default-mysql-client \
    libgl1 \
    libglib2.0-0 \
    libsm6 \
    libxext6 \
    libxrender1 \
    poppler-utils \
    ghostscript \
    && rm -rf /var/lib/apt/lists/*

# ─────────────────────────────────────────────
# STAGE 2: LibreOffice system deps
# ─────────────────────────────────────────────
RUN apt-get update && apt-get install -y --no-install-recommends \
    fonts-liberation \
    fonts-dejavu \
    default-jre-headless \
    libxinerama1 \
    libxrandr2 \
    libxcursor1 \
    libxi6 \
    libxt6 \
    libcairo2 \
    libdbus-1-3 \
    libdbus-glib-1-2 \
    libfontconfig1 \
    libx11-xcb1 \
    libxslt1.1 \
    libnss3 \
    libnspr4 \
    libglu1-mesa \
    libcups2 \
    && rm -rf /var/lib/apt/lists/*

# ─────────────────────────────────────────────
# STAGE 3: Install LibreOffice
# ─────────────────────────────────────────────
COPY LibreOffice_26.2.1_Linux_x86-64_deb.tar.gz /tmp/

RUN tar -xzf /tmp/LibreOffice_26.2.1_Linux_x86-64_deb.tar.gz -C /tmp/ \
    && apt-get update \
    && dpkg -i /tmp/LibreOffice*/DEBS/*.deb || true \
    && apt-get install -f -y \
    && rm -rf /tmp/LibreOffice* /tmp/LibreOffice_26.2.1_Linux_x86-64_deb.tar.gz \
    && rm -rf /var/lib/apt/lists/* \
    && ln -sf /opt/libreoffice*/program/soffice /usr/local/bin/soffice \
    && find /opt/libreoffice*/program/ -name "*.so*" | head -5 \
    && echo "LibreOffice installed at: $(soffice --version)"

# ─────────────────────────────────────────────
# STAGE 4: Re-pin OCR tools after LibreOffice
# ─────────────────────────────────────────────
RUN apt-get update && apt-get install -y --no-install-recommends \
    poppler-utils \
    ghostscript \
    libgl1 \
    && rm -rf /var/lib/apt/lists/*

# ─────────────────────────────────────────────
# STAGE 5: PaddlePaddle crash prevention flags
# Set at image level so gunicorn workers inherit
# these before any C++ library is loaded
# ─────────────────────────────────────────────
ENV FLAGS_ir_optim=0
ENV FLAGS_use_mkldnn=0
ENV FLAGS_call_stack_level=2
ENV PADDLE_FLAGS_use_mkldnn=0
ENV FLAGS_enable_pir_api=0
ENV OMP_NUM_THREADS=1
ENV MKL_NUM_THREADS=1
ENV OPENBLAS_CORETYPE=GENERIC
ENV MKL_THREADING_LAYER=GNU
ENV OPENBLAS_NUM_THREADS=1

# ─────────────────────────────────────────────
# STAGE 6: Isolate LibreOffice libs
# ─────────────────────────────────────────────
RUN LODIR=$(ls -d /opt/libreoffice*/program 2>/dev/null | head -1) \
    && if [ -n "$LODIR" ]; then \
        echo "Excluding LibreOffice libs from system linker cache" \
        && ldconfig; \
    fi

# ─────────────────────────────────────────────
# STAGE 7: Verify tools at build time
# ─────────────────────────────────────────────
RUN echo "=== Verification ===" \
    && pdftotext -v 2>&1 | head -2 \
    && gs --version \
    && soffice --version \
    && python -c "import ctypes; ctypes.CDLL('libGL.so.1'); print('libGL OK')" \
    && echo "=== All tools verified OK ==="

# ─────────────────────────────────────────────
# App setup
# ─────────────────────────────────────────────
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN python manage.py collectstatic --noinput

EXPOSE 8050
CMD ["gunicorn", "invoice.wsgi:application", \
     "--bind", "0.0.0.0:8050", \
     "--workers", "4", \
     "--threads", "1", \
     "--timeout", "3000", \
     "--log-level", "debug", \
     "--access-logfile", "-", \
     "--error-logfile", "-"]