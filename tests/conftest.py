"""Gedeelde testinstellingen. Alle namen, adressen en mailadressen in de tests
zijn NEPGEGEVENS (deze repository is openbaar): geen echte huurders of
verhuurders. Echte gegevens staan alleen in de database/env op de VPS."""
import os

# Nepnaam als ondertekening van huurdermails (live komt die uit deploy/app.env).
os.environ.setdefault("STEENHUB_AFZENDER_NAAM", "Joost Hendriks")
