# Kamernet-integratie — plan & bevindingen (handoff)

> Geschreven in de cloud-sessie van 2026-12-02 als overdracht naar de
> Claude-sessie die nu op de VPS draait (`/opt/kamerverhuur-scanner`, via
> `claude remote-control`, bestuurd vanaf de telefoon). Doel: alle context van
> vandaag op één plek, zodat we naadloos verder kunnen. **Geen secrets in dit
> bestand** (staat in git) — Kamernet-login hoort in `app.env` op de VPS.

## Wat de gebruiker wil

Vanuit Steenhub de **reacties op Kamernet-advertenties** kunnen uitlezen,
**ordenen en filteren**, en later eventueel **beantwoorden** en **advertenties
plaatsen/wijzigen/verwijderen**. Reden: er komen zoveel reacties binnen dat hij
"door de bomen het bos niet ziet" en zo moeilijk goede huurders eruit pikt.

**Harde eis:** *géén AI/tokens* in deze feature. Het overzicht werkt puur op
**filters die de gebruiker zelf instelt** (bijv. per advertentie/kamer, datum,
nieuw/al-beantwoord, en later eigen labels als "interessant"/"afgewezen").

## Belangrijke beslissingen (gebruiker, 2-12-2026)

- **Nieuw, schoon Kamernet-account met e-mail + wachtwoord**, mailadres
  `info@steenhub.nl`. Bewust een verse start: het oude account is een rommeltje
  (45 advertenties, veel dubbelingen) en de meldingen worden zo netjes
  gescheiden. Consequentie die hij accepteert: reacties op de óúde advertenties
  vallen buiten beeld.
- Login moet **e-mail+wachtwoord** zijn (géén "Login met Google" — Google
  blokkeert automatisering agressief).

## Technische bevindingen — login-onderzoek (headless Playwright)

Onderzocht vanuit de cloud-sandbox (datacenter-IP, vergelijkbaar met de VPS):

- **Geen officiële Kamernet-API** voor verhuurders/particulieren. Enige weg is
  de site aansturen met een **headless browser (Playwright/Chromium)** die
  inlogt als de gebruiker zelf. Dit is *geen scraping* van andermans data: het
  is automatisering van je eigen account/berichten.
- **Geen harde bot-blokkade:** geen Cloudflare-challenge, geen DataDome/PerimeterX.
  Site + login laden gewoon (HTTP 200).
- **Echte login zit op een aparte identity-server: `https://id.kamernet.nl/nl/login`**
  (bereik je via de "Inloggen"-knop op kamernet.nl; directe gok-URL's als
  `/inloggen` geven 404). Schoon formulier: `input#email` (type=email),
  `input#password` (type=password), plus verborgen `authRequestID`. Ook
  "Inloggen met Google" (accounts.google.com/gsi) als alternatief.
- **Onzichtbare reCAPTCHA Enterprise (v3, score-gebaseerd)** op de loginpagina
  (sitekey `6Le0rL8qAAAAAOglHEdvbAMyzpW-g8GkBFxJYzcZ`, size=invisible). **Die
  blokkeerde een geautomatiseerde poging NIET:** een nep-login (niet-bestaand
  e-mailadres) gaf netjes *"Onjuiste e-mail of wachtwoord. Probeer het nog eens."*
  terug — dus de backend verwerkte de poging gewoon, geen CAPTCHA-plaatjes, geen
  "verdachte activiteit", geen blokkade. Sterk signaal dat login te automatiseren is.
- **Geen 2FA op de loginpagina** gezien. Mogelijke restonzekerheid: een
  eenmalige apparaat-/mailverificatie bij de éérste echte login vanaf een nieuw
  IP. Zo ja: één keer handmatig de code uit de mail invoeren en daarna de
  **sessie-cookie bewaren** (sessie hergebruiken i.p.v. telkens inloggen).

### Verkenningsscripts (stonden in de cloud-scratchpad, niet in de repo)
`kamernet_probe.js` / `kamernet_login_find.js` / `kamernet_submit_probe.js` —
Playwright-scripts die homepage→login volgden, het formulier analyseerden en een
nep-submit deden. Launch met proxy + `ignoreHTTPSErrors` (sandbox); op de VPS
niet nodig. Niet gecommit (wegwerp-verkenning); hieronder staat genoeg om Fase 1
opnieuw op te bouwen.

## Aanpak — in fases, read-only eerst

Sluit aan op bestaande infra (DB via `kamerverhuur_scanner/db.py`, de communicatie-
module). **Fase 1 is de grootste winst en het laagste risico.**

1. **Fase 1 — reacties inlezen (read-only) + filterbaar overzicht.** Playwright
   logt met de bewaarde sessie in op `id.kamernet.nl`, leest per advertentie de
   reacties (naam, bericht, datum, link terug naar Kamernet), en zet ze in een
   SQLite-tabel in `state_dir`. Steenhub-pagina eromheen met **filters (geen AI)**:
   per advertentie/kamer, datum, nieuw/gelezen, eigen labels. Dedup op een
   stabiel id per reactie.
2. **Fase 2 — beantwoorden met goedkeuring.** Vanuit Steenhub een antwoord
   typen (evt. vaste sjablonen, géén AI) → browser plaatst het op Kamernet.
3. **Fase 3 — advertenties plaatsen/wijzigen/verwijderen** vanuit Steenhub.

## Waar het draait / aandachtspunten

- **Draait op de VPS** (Strato, 2 GB RAM, Ubuntu 24.04). Playwright+Chromium
  moet dáár beschikbaar zijn — **checken of het app-image/host Chromium heeft**;
  zo niet, een eigen compose-service of los script met Chromium erin. Let op het
  geheugen (steady-state ~1,2 GB in gebruik; er is 4 GB swap).
- **Netjes gedragen** tegen reCAPTCHA-score/ban: sessie-cookies hergebruiken,
  menselijk tempo, niet hameren, niet onnodig opnieuw inloggen.
- **Secrets:** Kamernet e-mail+wachtwoord als VPS-env in `app.env`, nooit in git/chat.
- Login-URL kan een verse `authRequestID` vereisen → begin de flow via de
  "Inloggen"-knop/landing, niet met een hardgecodeerde oude URL.

## Status / volgende stap

- [x] Login-haalbaarheid onderzocht — ziet er goed uit (zie boven).
- [x] **Chromium op de VPS (2-12-2026):** eigen image `Dockerfile.kamernet`
      (python:3.12-slim + `libatomic1` + `playwright==1.65.3` + alleen de headless
      Chromium-shell; 1.49 kende Debian trixie niet). Compose-service `kamernet` in
      profiel `kamernet` (start niet vanzelf, Actions-deploy bouwt 'm niet),
      `mem_limit 700m`, `shm_size 256m`. Een run duurt ~25 s en daarna is het geheugen weer vrij.
- [x] `scripts/kamernet_login_test.py` + **rooktest geslaagd vanaf de VPS**: de
      "Inloggen"-knop (een `button`, geen link) leidt naar
      `id.kamernet.nl/nl/login?authRequestID=…&target=tenant`; formulier `#email`/`#password`
      aanwezig. Valkuilen: de kale login-URL geeft `/bad-request` (geen authRequestID), en
      `wait_for_url` moet `wait_until="domcontentloaded"` hebben (het load-event komt niet door reCAPTCHA).
- [ ] Gebruiker maakt nieuw Kamernet-account (e-mail+wachtwoord, `info@steenhub.nl`).
- [ ] `KAMERNET_EMAIL` / `KAMERNET_PASSWORD` in `deploy/app.env` op de VPS.
- [ ] Echte inlogtest: `cd deploy && docker compose --profile kamernet build kamernet &&
      docker compose --profile kamernet run --rm kamernet` → GELUKT / VERIFICATIE GEVRAAGD /
      FOUT + screenshot in `deploy/data/kamernet/`; sessie-cookies in `data/kamernet/sessie.json`.
      Let op: de flow staat op `target=tenant`; checken of een verhuurder daarna bij de eigen
      advertenties/reacties komt.
- [ ] Op basis daarvan Fase 1 bouwen (inlezen + filter-overzicht).

## Context: wat er vandaag al LIVE ging (los van Kamernet)

Op branch `claude/student-housing-rent-tracker-u2fb2f`, uitgerold:
- Bezichtiging-overzichtsmail: afgezegden (rode knop) vallen eruit; eindtijd bij
  "voorstel maken" is optioneel geworden.
- **"Herinnering sturen"**-knop per dag op Ingeplande bezichtigingen: reminder
  met alleen een rode afzeg-knop (geen nieuwe bevestigingsvraag), BCC naar beheerder.
- **"Huisgenoten inlichten"**-knop per dag: voorgevulde (bewerkbare) mail naar de
  huidige bewoners met de naam van de vertrekkende huurder, tijdvak en aantal
  bezichtigingen — voert naar "mail het hele huishouden".
