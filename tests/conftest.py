"""Gedeelde testinstellingen. Alle namen en mailadressen in de tests zijn
NEPGEGEVENS (deze repository is openbaar). Echte waarden staan alleen in de env
op de VPS (deploy/fundazoeker.env)."""
import os

# Nepadres voor de stille BCC (live: KANSEN_STILLE_BCC uit de env).
os.environ.setdefault("KANSEN_STILLE_BCC", "meelezer@example.com")
