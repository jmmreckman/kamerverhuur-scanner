FROM python:3.12-slim

WORKDIR /app

# rclone: voor het automatisch wegschrijven van getekende contracten naar
# Drive (zie kamerverhuur_scanner/drive_sync.py) - gebruikt in plaats van het
# Google service account, dat zelf 0 GB Drive-opslag heeft.
# fonts-dejavu-core: lettertype met o.a. Poolse/Tsjechische tekens (ł, ń, ř) voor de
# contract-PDF's (xhtml2pdf's standaard-Helvetica kent alleen West-Europese tekens).
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl unzip fonts-dejavu-core \
    && curl https://rclone.org/install.sh | bash \
    && apt-get purge -y curl unzip && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PYTHONUNBUFFERED=1
# rclone's config (incl. de Drive-inlogtoken, zie hierboven) moet in de
# blijvend gekoppelde data-map staan (STATE_DIR=/app/data, gekoppeld aan een
# volume in docker-compose.yml) - anders staat 'ie alleen in de schrijfbare
# laag van de container, en verdwijnt hij zodra de container een keer
# opnieuw wordt opgebouwd (bv. bij elke herdeploy).
ENV RCLONE_CONFIG=/app/data/rclone.conf

EXPOSE 8000

# Threaded workers (gthread): zelfde 2 PROCESSEN (dus zelfde RAM-voetafdruk op de
# 2GB-VPS), maar elk proces handelt meerdere requests tegelijk af via threads. Zo
# blokkeert een trage I/O-call (rclone naar Drive tot 120s, een AI-call tot 45s,
# media serveren) niet langer de hele site - de snelle database-pagina's en login
# blijven responsief. Het trage werk is wachten op I/O/subprocessen (geeft de GIL
# vrij), geen rekenwerk, dus de 2 vCPU's raken hier niet door overbelast. Threads
# delen het procesgeheugen, dus een paar erbij kost vrijwel geen RAM.
CMD ["gunicorn", "-w", "2", "-k", "gthread", "--threads", "4", "-b", "0.0.0.0:8000", "--timeout", "120", "webapp.app:create_app()"]
