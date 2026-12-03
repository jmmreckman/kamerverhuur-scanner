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

## Afgesproken scope (gebruiker, 3-12-2026) — vervangt de oude fase-indeling

1. **De gebruiker maakt zelf de advertenties op Kamernet**: vier studentenhuizen (Kamernet-
   functie "Studentenhuis") met de kamers eronder. Die blijven als basis bestaan.
2. **Steenhub activeert/deactiveert** een kamer-advertentie. Bij activeren alleen aan te passen:
   **startdatum, einddatum en huurprijs**; de rest blijft zoals de advertentie al is.
   Koppeling Kamernet-advertentie <-> Steenhub-pand/kamer vastleggen.
3. **Alle inkomende reacties in een lijst op Steenhub.** De gebruiker kiest zelf (filters/
   aanvinken, geen AI) wie het **standaardbericht** krijgt: een verwijzing naar de bestaande
   aanbodpagina-advertentie op Steenhub (`/aanbod/...`), waar ze hun gegevens achterlaten
   (bestaande Aanmeldingen-flow). Versturen alleen na een klik van de gebruiker.
- Niet filteren op geslacht/afkomst (gelijke behandeling). "Alleen studenten" mag (4+-vergunning).
- Laag verkeer: sync overdag ~1x/uur met de bewaarde sessie; bij verlopen sessie 1x opnieuw
  inloggen, mislukt dat -> mail aan de beheerder, niet blijven proberen.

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
- [x] Account `info@steenhub.nl` + creds in `deploy/app.env`.
- [x] **Echte login GELUKT (3-12-2026)**; sessie in `deploy/data/kamernet/sessie.json`. Valkuilen:
      (1) op Enter drukken verstuurt het kale HTML-formulier zonder reCAPTCHA-token -> `/api/login`
      404 -> melding "onjuiste e-mail of wachtwoord"; daarom de knop INLOGGEN klikken. (2) Op
      verzoek van de gebruiker draait de browser zonder automation-vlag en met een gewone
      user-agent (reCAPTCHA Enterprise-score). `target=tenant` is geen probleem: één account,
      ook verhuurder-menu.
- [x] Rondgekeken (ingelogd, alleen lezen): `mijn-advertenties` (actief/inactief/concept,
      zoeken, "Automatisch antwoord"), `mijn-berichten/default` (gesprekken), wizard
      `maken-advertentie/new/step-1..3` (type -> details/voorkeuren -> media/beschrijving).
      Interne JSON-API met de sessie-cookies: `GET /services/api/listing/mylistings-count`,
      `GET /services/api/conversation/auto-reply`, `GET /services/api/account/subscription`,
      `POST /services/api/account/verification-status`. Gratis account; telefoon/ID nog niet
      geverifieerd (doet de gebruiker).
- [x] **Eerste advertentie live (3-12-2026)**: Menkemaborgstraat 6, listing-id `2423053`
      (`/voorbeeldweergave/<id>/myadverts`, bewerken `/maken-advertentie/<id>/step-1..3`).
      Telefoon/ID nu geverifieerd. De lijst "Mijn advertenties" en "Berichten" komen server-side
      gerenderd (HTML), geen JSON-call.
- [x] **Bewerk-API (supplyflow), JSON-POSTs met de sessie-cookies**, elk `{"listingID": <id>, ...}`:
      `cra-availability` `{rentalPeriodID, availabilityStartDate "2027-01-01T00:00:00",
      availabilityEndDate, viewingDateTime}`; `cra-rentalprice` `{rent, isGWEInclusive, deposit,
      additionalCosts}`; ook `cra-roomtype`, `cra-address`, `cra-studenthouse`,
      `cra-surface-furnishing`, `cra-ownertype`, `cra-details`, `cra-preferredtenant`.
      **VALKUIL: een wizardstap OPENEN slaat meteen op** ("Automatisch opgeslagen") - alle
      cra-calls van die stap gaan direct de deur uit. Dus nooit stappen "even bekijken"; in de
      koppeling alleen gericht `cra-availability`/`cra-rentalprice` aanroepen met de volledige
      huidige waarden. Kamernet keurt wijzigingen handmatig goed (tot 2 uur).
- [x] **Reactie-velden** (lijst `mijn-berichten/default`, gesprek
      `/mijn-berichten/default/conversaties/<id>?fromListingID=0`): naam, datum, advertentie
      ("Straat - €prijs - m²"), vrije tekst, en vast: Verblijfsduur, Geslacht, Leeftijd, Beroeps
      (bv. Werkende student), Gesproken taal, Huisdieren, Verwachte verhuisdatum, Mensen verhuizen.
- [x] **Basis reacties live (3-12-2026)**: sync + `/kamernet`-pagina + cron (zie CLAUDE.md §4).
      Filter per advertentie: `mijn-berichten/default?listingID=<id>&pageNo=<n>` (routeParams echoot
      listingID/pageNo -> zo controleert de sync dat het filter werkte). Gesprekken worden niet
      geopend, dus "gelezen" blijft van de gebruiker. Inactieve advertenties: `?listingStatus=1/2`
      (gegokt, schaadt niet). Menkemaborg-advertentie 2423053 gekoppeld aan "First floor garden side";
      die kamer staat ook op steenhub.nl/aanbod met dezelfde tekst/foto's.
- [x] **Inactiveren**: knop opent een dialoog met verplichte reden (radio's "iemand gevonden" /
      "(nog) niemand gevonden" + subredenen) en de waarschuwing dat **alle reageerders automatisch een
      bericht krijgen**. Daarom nog NIET uitgevoerd (gebruiker wilde nog geen berichten aan reageerders).
- [ ] Standaardbericht: Kamernet blokkeert www./http-links in berichten -> tekst "steenhub.nl/aanbod".
- [ ] Nog te verkennen (met akkoord, want het muteert): endpoint van "Inactiveren"/"Activeren"
      en van een bericht versturen (antwoordformulier in het gesprek).
- [ ] Gebruiker zet de 4 studentenhuizen + kamers op Kamernet (+ telefoon/ID-verificatie).
- [ ] Dan verkennen: API-calls voor activeren/deactiveren + datums/prijs wijzigen, en de
      gesprekken-API (velden van een reactie). Daarna bouwen volgens de scope hierboven.

## Context: wat er vandaag al LIVE ging (los van Kamernet)

Op branch `claude/student-housing-rent-tracker-u2fb2f`, uitgerold:
- Bezichtiging-overzichtsmail: afgezegden (rode knop) vallen eruit; eindtijd bij
  "voorstel maken" is optioneel geworden.
- **"Herinnering sturen"**-knop per dag op Ingeplande bezichtigingen: reminder
  met alleen een rode afzeg-knop (geen nieuwe bevestigingsvraag), BCC naar beheerder.
- **"Huisgenoten inlichten"**-knop per dag: voorgevulde (bewerkbare) mail naar de
  huidige bewoners met de naam van de vertrekkende huurder, tijdvak en aantal
  bezichtigingen — voert naar "mail het hele huishouden".
