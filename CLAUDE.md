# CLAUDE.md — projectgeheugen Steenhub

> Dit bestand wordt elke sessie automatisch ingeladen. Het is het blijvende
> geheugen voor deze repo en de Steenhub-apps. **Houd het actueel en opgeschoond:**
> werk het bij zodra er iets structureels verandert (nieuwe app, branch, regel,
> architectuurkeuze), en haal verouderde dingen weg. Houd het feitelijk en bondig.
>
> **⚠ DEZE REPOSITORY IS OPENBAAR op GitHub.** Iedereen kan alles lezen, ook de oude
> versies. Zet in GEEN enkel bestand (code, tests, README, CLAUDE.md, docs, voorbeelden,
> commitberichten) gegevens die niet voor iedereen bedoeld zijn: geen namen/mail/telefoon/
> IBAN van de eigenaar, mede-eigenaren of huurders, geen huisnummers, bedragen of
> contractgegevens van echte panden, geen IP's/contractnummers/sleutels. Gebruik in
> tests en voorbeelden nepwaarden (Jan Jansen, jij@example.com, NL55BUNQ2000000001).
> Echte gegevens horen alleen in de env/database op de VPS.
> **Alle namen/adressen/mailadressen in `tests/` zijn nep** (dec 2026 opgeschoond, zie
> `tests/conftest.py`); de tests worden nooit door de site gebruikt. Wat de site in mails
> zet komt uit de env: ondertekening huurdermails = `STEENHUB_AFZENDER_NAAM`, mails aan de
> beheerder = `EMAIL_BCC_BEHEERDER` (valt terug op `EMAIL_BCC`). Zet dus nooit een echte
> naam of adres als vaste waarde in de code. Oude versies op GitHub bevatten nog wel echte
> gegevens (alleen te verhelpen door de repo privé te maken).

> **Bewust NIET in dit bestand** (want het wordt gecommit naar GitHub + uitgerold
> naar de VPS): persoonlijke/financiële gegevens en data van derden — concrete
> WOZ-waarden van kandidaat-panden, leningen, namen van mede-eigenaren
> of huurders, koopovereenkomsten, onderhandelingsstrategie. Die horen in de lopende
> chat of een privé-document, niet in de repo. Hieronder staan alleen technische
> projectkennis en algemene (openbare) domeinregels.

> **Draai je op de VPS (`/opt/kamerverhuur-scanner`, remote-control-sessie)?** Lees dan
> eerst **`docs/overdracht-vps-sessie.md`** — dat is de overdracht met de deploy-/VPS-
> realiteit (o.a.: de auto-deploy doet `git reset --hard` op deze map, dus altijd
> committen+pushen) en de startchecklist. Daarna dit bestand, dan `docs/kamernet-plan.md`.

---

## 1. Wat is dit

Eén monorepo (`jmmreckman/kamerverhuur-scanner`) met **meerdere los uitgerolde
apps**, elk op een eigen branch die naar een eigen subdomein deployt. De repo bevat
de volledige boomstructuur op elke deploy-branch; per subdomein wordt een andere
app-map/branch gedraaid.

Eigenaar/hoofdgebruiker: de beheerder, kamerverhuur-belegger in Rotterdam
(contactgegevens staan in de env, niet hier). Er is een mede-gebruiker met beperkte
pandtoegang. Waarde die de gebruiker expliciet vraagt: **eerlijk, gekalibreerd,
niet-sycofantisch** advies — liever een onderbouwde tegenwerping dan meegaan.

**Tech-context gebruiker:** heeft een **Homey Pro** (home-automation hub) en tweakt
graag — mogelijk bruikbaar als relay/koppeling voor ideeën (bv. een device → Homey-flow →
webhook naar de VPS). Heeft Bold **Elite** op (vrijwel) alle kamerverhuur-sloten, mét
**Bold Connect**-bridges (dus cloud-activaties stromen continu).

---

## 2. Apps / subdomeinen → map → branch

| Subdomein | Map | Branch | Wat het is |
|---|---|---|---|
| **steenhub.nl** (hoofd-app) | `webapp/` | `claude/student-housing-rent-tracker-u2fb2f` | Huurdersadministratie: betalingen-check (bunq), huurcontracten, documenten, tekenportaal, aanbod/aanmeldingen, bezichtigingen, winstberekening, pandkiezer. |
| **kansen.steenhub.nl** | `kansen_site/` | `claude/rotterdam-property-scraper-impfg0` | Funda/woning-scanner + interactieve **rekentool** per woning (investeringsberekening, rente/ICR, "aan te tonen eigen middelen"), rentegrafiek, mailvoorkeuren. |
| **gewicht.steenhub.nl** | (andere branch) | `claude/weight-tracking-portal-x3phgn` | Gewicht-tracking. Compose-service `weight-tracker` in `deploy/docker-compose.yml`, gebouwd vanaf die branch als remote git-context. |
| **opdracht.steenhub.nl** | `/opt/opdracht` (eigen repo `jmmreckman/opdracht`) | `claude/opdracht-steenhub-platform-kam5l2` | Opdrachten-platform. Eigen compose-project in `/opt/opdracht`, niet in deze repo. |
| **rommel.steenhub.nl** | `/opt/rommel-sorteren` (eigen repo `jmmreckman/rommel-sorteren`) | `main` | Rommel sorteren. Eigen compose-project in `/opt/rommel-sorteren`, niet in deze repo. |

Andere remote branches gezien: `claude/funda-scraper-script-ovafC` (vroege
funda-scraper, waarschijnlijk voorloper van kansen). `main` = basis.

> Mapping bevestigd op de VPS (2-12-2026) via Caddyfile + container-labels. De oude
> Apify-scans (`apify-dagelijks`/`-wekelijks`) zijn in juli 2026 uit de kansen-code
> gehaald (vervangen door de gratis beschikbaarheid-check); de achtergebleven
> containers zijn op 13-12-2026 opgeruimd.

**Deze CLAUDE.md staat idealiter op beide actieve deploy-branches** (student-housing
én rotterdam-property-scraper), zodat hij laadt ongeacht welke app in bewerking is.

---

## 3. Deploy & build

- Push naar een deploy-branch → **GitHub Actions** (`.github/workflows/deploy.yml`)
  SSH't naar de VPS en rolt via `docker compose` uit naar het bijbehorende subdomein.
- **Testpoort (dec 2026):** de workflow draait eerst job `test` (Python 3.12 +
  `requirements.txt` + `pytest`) op GitHub; pas als die groen is volgt `deploy`. Rode
  tests = géén uitrol (VPS blijft op de vorige versie). Houd de suite dus groen.
- **Tests op de VPS zelf** (nooit in de live container, nooit read-only mount — sqlite):
  `docker run --rm -m 700m -v "$PWD":/src:ro deploy-app sh -c "cp -r /src /tmp/w && cd /tmp/w && pip install -q pytest && python -m pytest -q"`.
- **Pushen vanaf de VPS:** deploy key (schrijfrechten) via ssh-alias `github-kamerverhuur`,
  alleen als push-URL van `origin`; fetch blijft https (de Actions-deploy merkt niets).
- De Dockerfile installeert `requirements.txt`. Nieuwe runtime-dependency → in
  `requirements.txt` zetten.
- Secrets staan als VPS-env (`fundazoeker.env` / `app.env`) en als **GitHub Actions
  secrets** (`DEPLOY_SSH_KEY` / `DEPLOY_HOST` / `DEPLOY_USER`), **nooit in git**.

### Hosting / server (feiten)
- **Provider: STRATO** — pakket **"STRATO VPS Linux S (a12.nl)"**.
  Draait fysiek op IONOS-infra (zelfde moederbedrijf; een IP-whois toont daarom
  "IONOS SE", niet Strato — geen tegenstrijdigheid).
- **SSH:** `ssh root@<server-IP>` (Ubuntu 24.04; het IP = het A-record van steenhub.nl); de **sleutel/wachtwoorden horen NIET in
  git** (zie boven).
- **Specs: 2 vCPU, 2 GB RAM, 90 GB schijf — klein.** Steady-state draait er ~1,2 GB
  RAM aan containers (webapp, gewicht, kansen, 3 scanners, caddy). Krap maar werkt.
- **Swap:** er staat sinds okt 2026 een **4 GB swapfile** (`/swapfile`,
  `vm.swappiness=10`) als vangnet tegen OOM tijdens builds. Blijft staan via
  `/etc/fstab`.
- **Beheer/reboot:** via **strato.nl → Login (Kundenlogin) → pakket "STRATO VPS
  Linux S" → Overzicht → Serverdetails**. Knoppen: *Opnieuw opstarten*, *Stoppen*,
  *VNC-console*, *Reddingssysteem*. **NOOIT "Opnieuw installeren"** — dat wist de
  hele server.

### Build-regels — NIET te snel/te zwaar bouwen (les okt 2026)
> Op deze 2 GB-box kan een te zware of parallelle build het geheugen opvreten →
> hele VPS onbereikbaar (óók SSH), site geeft "connection timed out", terwijl
> Strato nog "Draait" toont (OS hangt door OOM).
- **Niet meerdere deploys kort achter elkaar pushen.** Elke push = een build op de
  VPS; overlappende builds stapelen op. Push **één branch tegelijk en wacht tot de
  Actions-run groen is** voor de volgende.
- **Geen `--no-cache`** en **niet álle services tegelijk** herbouwen. Per push alleen
  de services van de app die je uitrolt, mét laag-cache:
  - **steenhub-deploy:** git pull op VPS, dan `docker compose build app
    dagelijkse-check winst-snapshot verwarming-check` + `up -d` van diezelfde
    services (ze delen één image).
  - **kansen-deploy:** bouwt `fundazoeker kansen beschikbaarheid-check
    vergunningen-index` vanaf een remote git-context (kortlevende `GITHUB_TOKEN` via
    tijdelijke `docker-compose.override.yml`), mét cache.
- **Herstel bij een platte VPS:** SSH én site timen out = OS hangt (meestal OOM).
  Fix = **harde reboot via het Strato-paneel** (buiten SSH om). Containers staan op
  `restart: unless-stopped`, dus ze komen vanzelf terug op de laatst-gebouwde images
  (de vorige werkende versie). Een mislukte/halve deploy raakt de draaiende containers
  niet — die blijven de oude, werkende images draaien tot een build+`up -d` slaagt.
- **Toekomst-optie (bij vaak deployen):** images in GitHub Actions bouwen en de VPS
  alleen `docker compose pull` + `up -d` laten doen → de VPS compileert dan nooit meer
  iets. RAM naar 4 GB is comfort, geen noodzaak.

---

## 4. Waar zit wat (per app)

### steenhub.nl (`webapp/`, package `kamerverhuur_scanner/`)
- `webapp/app.py` — Flask-routes (dashboard, betalingen, contracten, documenten,
  tekenportaal, pandkiezer, panden-beheer, gebruikers).
- `kamerverhuur_scanner/sheet_client.py` — Google Sheets lezen/schrijven
  (`gspread`, service account). Kolomindeling Huurders A–AD staat hier
  (`HUURDERS_HEADER` + `COL_*`). **`bouw_sheet_structuur()` / `SheetClient.bouw_structuur()`**
  bouwt bij een nieuw pand automatisch alle tabbladen + koprijen (Huurders, Historie,
  Aanmeldingen, Bezichtigingen, Vertrokken). `sheet_id_uit_invoer()` haalt het ID uit
  een geplakte link.
- **Indeling / kapstok (opgeschoond 20-12-2026, zie memory site-minimaal):** onderbalk Panden · Todo · Financiën · Menu.
  Pand-dashboard-tegels: Betalingen, Contracten, Huurders, Kamers, **Verhuur** (tabs Aanmeldingen | Bezichtigingen,
  `_verhuur_tabs.html`; Documenten-tab weg dec 2026: documenten in Drive, meldingen per mail), Verwarming, **Winst**. Mail huishouden/Opzegging/Sleutels/Vertrokken staan op de
  Huurders-pagina. **Financiën** = tabs Winst (`/winst-overzicht`) | Huur & ICR (`/huur-overzicht`), `_financien_tabs.html`.
  **Meldingen** = één pagina mail + telefoon (`/meldingen` = `/account/mail-voorkeuren`, endpoint `mail_voorkeuren_overzicht`).
  Logboek testaccount via Gebruikers. Contracten: per contract Bekijken, Bewerken + Concept mailen (alleen concept), Ondertekenen
  (getekend = nieuwe tekenronde), Definitieve bevestiging, Verwijderen (rood); geen PDF/"Meer…"/"Naar Drive zetten"-knop meer;
  "Proefcontract" vinkje = niet terugschrijven naar de huurder. Verzoek tot tekenen: vinkje "Nu alleen de borg" (mail vraagt alleen de borg, eerste huur vóór de ingangsdatum; `ronde["alleen_borg"]`, ook voor de herinnering). Weggehaald: Drive-verkenner (Documenten-pagina),
  "Betaalgeschiedenis aanvullen"-knop, tabel niet-gekoppelde betalingen (Betalingen), "Licht huurders in", aparte Telefoonmeldingen-pagina, Terug-knoppen en uitlegteksten.
- `kamerverhuur_scanner/runner.py` — `run_check()` (betaalcontrole),
  `bereken_winstoverzicht()`, `backfill_geschiedenis()`. **Handmatig goedkeuren**
  (nov 2026): op de Betalingen-pagina kun je een kamer per knop handmatig op
  "Betaald" (groen) zetten — handig bij huurderwissels/rommelige overboekingen.
  Opslag per pand+maand in `state.*_handmatig_betaald` (`handmatig_betaald_<slug>.json`,
  onthoudt de origineel-status voor "ongedaan maken"). `run_check()` overlayt
  goedgekeurde kamers → `Status.BETAALD` vóór de side-effects, dus het werkt door
  naar sheet, Historie, cache én de "alles betaald"-melding; herinneringen vallen
  weg. Klikken patcht direct de cache (`overschrijf_status_in_cache`) zodat de
  pagina meteen groen toont zonder nieuwe bunq-controle. Geldt per kalendermaand
  (nieuwe maand = opnieuw).
- `kamerverhuur_scanner/bunq_client.py` — bunq-API (betalingen ophalen).
- **Afschrijvingsbewaking** (dec 2026, `kamerverhuur_scanner/afschrijvingsbewaking.py`): per bunq-
  rekening de vaste lasten (zelfde herkenning als de winstpagina) met hun normale afschrijfdag
  (mediaan, t.o.v. de maandwissel). Ontbreekt er `MARGE_WERKDAGEN` (2) werkdagen + de normale spreiding
  na die dag nog een afschrijving, dan één mail per pand+last+maand aan de **beheerder**
  (`EMAIL_BCC_BEHEERDER`, valt terug op `EMAIL_BCC`; niet de mede-eigenaren), vanaf info@. Bedrag maakt
  niet uit (energie wijzigt), maar wordt gebruikt om te zien of hij van de rekening van een ánder pand
  ging (Domivest int voor alle panden vanaf dezelfde IBAN). Draait in `dagelijkse-check` rond 9:00
  (en bij opstarten overdag). Gemeld-administratie: `<state_dir>/afschrijving_meldingen.json`.
  Mailvoorkeur-type `afschrijvingen`. Een definitief gestopte last: negeren op de winstpagina.
- **In bunq verplaatste betalingen** ("Payment moved from A to B"): `winst.corrigeer_verplaatste_betalingen()`
  haalt bij A de oorspronkelijke afschrijving weg (terugboeking, zelfde bedrag, ≤45 dagen) en laat de
  boeking bij B tellen als afschrijving van de partij met hetzelfde bedrag (bv. de hypotheek). Gebruikt
  door de winstberekening én de afschrijvingsbewaking. Knop **"Nu bijwerken"** op het winst-totaal-
  overzicht rekent alle panden direct opnieuw door.
- **Winst-meetpunten bewerken** (dec 2026): knop "Meetpunten aanpassen" onder de winstgrafiek →
  `/pand/<slug>/winst/meetpunten`, tabel om foute metingen aan te passen/verwijderen (uitschieters
  t.o.v. de mediaan van de buren gemarkeerd). `state.bewaar_winst_geschiedenis()`.
- `kamerverhuur_scanner/drive_sync.py` + `drive_browse.py` — Drive via **rclone** (drive_browse alleen nog voor WWSO).
- `webapp/tekenportaal.py` + `handtekening.py` + `ondertekenen.py` + `contracts.py`
  — document/contract tekenen (pymupdf stempelt, xhtml2pdf voor contracten).
  **"Opnieuw tekenen"** (nov 2026): knop op een getekend contract (Contracten-pagina) die
  via `contracts.hergebruik_als_nieuw_concept()` een VERS concept maakt met exact dezelfde
  inhoud (ingangsdatum/afspraken ongewijzigd) + een leeg handtekeningenblok, en doorstuurt
  naar de bestaande tekenverzoek-flow → nieuwe ondertekenronde met verse tekendatum. Bron bij
  voorkeur het oorspronkelijke concept (markers + leeg blok nog intact; in de getekende versie
  zijn die juist weggepartitioneerd); is dat concept weg, dan wordt in de getekende HTML het
  `<table class="handtekeningen">`-blok teruggezet naar leeg (afspraken exact behouden), met als
  laatste redmiddel hergeneratie uit de metadata. Nieuwe bestandsnaam met datum-van-vandaag
  (-2/-3 bij meerdere op één dag). **E-mail/gegevens**: de metadata náást een ouder getekend
  contract kan leeg zijn, dus de route haalt ze terug via `_bevestiging_metadata` (oorspronkelijke
  concept-metadata + ondertekenronde) en valt terug op de Huurders-sheet (`Tenant.email`), en
  verrijkt daarmee het verse concept (`contracts.werk_metadata_bij`). Voor bv. een gemeente die een
  handtekening < 3 maanden oud eist voor de inschrijving.
- `kamerverhuur_scanner/models.py` — dataclasses (`Pand`, `Tenant`, …).
- **Kamernamen = Engels, één conventie** (dec 2026): `Ground floor street side`, `First floor
  garden side`, `Second floor …`, `Attic`, `Upper floor rooms` (Dordtselaan) e.d. - geen eigen NL-
  afkortingen meer (BG/1e/zolder). De naam staat letterlijk in mails ("the room at <pand> (<kamer>)"),
  op de aanbodpagina, als standaard-kameromschrijving in artikel 1 van nieuwe contracten en als
  WWSO-bestandsnaam. **Hernoemen kan alleen goed via `kamerverhuur_scanner/kamer_hernoemen.py`**
  (de kamernaam is een sleutel in DB's, JSON-state, mediamappen, documentverzoeken, sleutellijst en
  Drive-WWSO); grid en "huurder bewerken" roepen dat automatisch aan, en
  `scripts/hernoem_kamers.py <mapping.json> [--droog]` doet het in bulk. Oude namen blijven als alias
  (`<state_dir>/kamer_aliassen.json`): oude links sturen door, oude contracten (bewust ongewijzigd)
  blijven bij de kamer zichtbaar, WWSO vindt ook een rapport onder een oude naam. Tado/evohome-
  zonenamen (de knoppen zelf) houden hun oude naam; de koppeling in Steenhub is wat telt.
- **Eén bron voor contractgegevens** (dec 2026): huurdergegevens staan in de Huurders-grid, huur in de Kamers-grid
  (kale + servicekosten; totaal en borg = 2x kale), begin/einde huur = `contract_startdatum/-einddatum`, bewerkbaar in
  béide grids (vervangt "beschikbaar per/tot"; `Tenant.huur_vanaf/huur_tot`). Een concept maken (handmatig of via het
  documentverzoek) zet de kandidaat direct op de kamer (`_schrijf_contract_terug_naar_sheet`; zittende huurder ->
  Oude huurders), behalve een proefcontract. Opslaan van een grid bouwt de open concepten van die kamer opnieuw op
  (`_ververs_open_concepten`; niet als er al een ondertekenronde loopt). In "Concept bewerken" zijn bedragen altijd en
  huurdergegevens/datums (als de kandidaat op de kamer staat) alleen-lezen; een andere kamer kiezen verhuist de kandidaat.
- **Google Contacten** (dec 2026, `kamerverhuur_scanner/google_contacten.py`, pagina `/google-contacten` in het accountmenu):
  een nieuwe huurder (concept zet kandidaat op de kamer, `_schrijf_contract_terug_naar_sheet`) wordt op de achtergrond contact
  "RDAM <afkorting> <voornaam> <kamer>" in de Google Contacten van de beheerder; bestaat het nummer al, dan alleen hernoemen.
  Nummer uit het formulier, anders uit bezichtiging/aanmelding (met landcode, ook in de huurdersrij gezet). OAuth-webclient via
  env `GOOGLE_CONTACTS_CLIENT_ID/SECRET` (project van de Drive-client, People API aan, redirect `/google-contacten/callback`);
  token in `<state_dir>/google_contacten_token.json`, nooit in git. Knop "Huidige huurders toevoegen" doet alle panden in één keer.
  Consent screen staat op **In production** (anders verloopt de koppeling na 7 dagen); daarvoor eist Google de openbare
  privacypagina `/privacy` (`aanbod_privacy`, `privacy.html`).
- **Opmaak** (dec 2026): keuze per gebruiker in het menu (accountblok, `.nav-opmaak`, POST `/opmaak` met `terug`),
  opgeslagen in `<state_dir>/opmaak.json` (`state.laad_opmaak`, `state.OPMAKEN`). **Basis** = standaard. **Natuur** geldt voor alle
  ingelogde pagina's (niet /aanbod): contextprocessor `_opmaak` zet body-klasse `opmaak-natuur natuur-dag|natuur-nacht`, base.html
  een vaste fotolaag (`webapp/static/opmaak/{meer,nacht}-{staand,breed}-1.webp`, versie in de naam, 1 jaar cache; CC BY-SA 4.0,
  naamsvermelding in het menu). Alles via de kleurvariabelen (doorschijnende vlakken; overdag losse tekst wit, binnen vlakken
  donker); geen blur op kaarten (snelheid), alleen op balken en rij-tegels. Dag/nacht + weer uit `kamerverhuur_scanner/weer.py`
  (Open-Meteo, 15 min cache, ververst op de achtergrond; pagina wacht nooit); startpagina toont temperatuur. Nieuwe opmaak =
  waarde in `OPMAKEN` + CSS onder de eigen body-klasse.
- **Kamers vs Huurders** (dec 2026): één DB-rij per kamer (kamer + huidige huurder), maar twee gescheiden
  pagina's. **Kamers** = de kamer + aanbod (tegel -> Kamer adverteren; Bewerken = verticale grid `kamers_grid`:
  naam/status/**kale huur + servicekosten** (= invulbasis, `Tenant.kamer_kale_huurprijs`/`kamer_servicekosten`; totale huur en borg = 2x kale volgen automatisch via `Tenant.vraag_*`, ook in aanbod, advertentie en het voorinvullen van nieuwe contracten; `static/huur-rekenen.js` rekent live mee in contract- en huurdersformulieren)/m²/beschikbaar/studenten; kamers toevoegen/hernoemen/verwijderen, bewoonde kamer niet).
  **Huurders** = de huurder (tegel -> `kamer_detail` = huurderpagina; Bewerken = verticale grid `huurders_grid`
  met álle velden incl. contractgegevens, `#k-<row_index>` springt naar de kolom). Naam wijzigen in de grid =
  huurderwissel (`_wissel_huurder_indien_nodig`: archiveren + Drive-map). Het losse formulier `huurder_bewerken`
  is weg (GET stuurt door naar de grid; POST bestaat nog).
- **Bezichtiging-bevestiging (groene/rode knop)** (nov 2026): de Engelstalige
  bevestigingsmail (`webapp/bezichtiging.py: bouw_bevestigingsmail`) bevat nu een
  groene knop "Yes, I confirm and will attend" en rode knop "No longer interested"
  (HTML-variant + platte-tekst-terugval met dezelfde links; `mailer.verstuur_email`
  kreeg een `html=`-parameter). Elke bezichtiging krijgt bij het inplannen een
  niet te raden `token` (nieuwe kolommen `token`/`reactie`/`reactie_op` op de
  `bezichtigingen`-tabel, via `_EXTRA_KOLOMMEN`-migratie). De publieke route
  `/pand/<slug>/bezichtiging/<token>/<bevestigen|afzeggen>` (geen login) zet de
  reactie — idempotent, **laatste klik wint**, met de tegengestelde knop op de
  landingspagina zodat een mis-klik/mail-scanner-prefetch te corrigeren is
  (`bezichtiging_reactie.html`). Op het Ingeplande-bezichtigingen-overzicht staan
  bevestigde/onbeantwoorde bezichtigingen in het **actieve** deel (met status-badge),
  en wie afzegt zakt naar een aparte **Afgezegd**-sectie (blijft wél in de lijst,
  tijdslot weer vrij). `DbClient.get_bezichtigingen_rijk()` + `zet_reactie_via_token()`;
  `get_bezichtigingen()`/`groepeer_per_datum()` bleven 10-koloms (ongewijzigd).
- **"Wil je huren?" na de bezichtiging** (dec 2026): per bezichtiger een groene knop op het bezichtigingen-
  overzicht -> bewerkbare voorbeeldmail (`interesse_voorbeeld`) -> mail met groene/rode knop (zelfde `token` als de
  bevestigingsmail). Publieke route `/pand/<slug>/interesse/<token>/<ja|nee>`: rood = direct vastgelegd; groen =
  formulier met opmerking (startdatum/voorkeur kamer) + definitief-knop, daarna automatisch het documentverzoek
  (`bouw_documentverzoek_mail(..., na_interesse=True)`, zonder toezegging) en een seintje aan de beheerder. Kolommen
  `interesse`/`interesse_op`/`interesse_opmerking`/`interesse_gevraagd_op` op `bezichtigingen`.
- **Postvak info@ - alleen nog de basislaag** (UI weggehaald dec 2026; de gebruiker leest info@ in de
  Gmail-app). `webapp/postvak.py` blijft bewaard (los getest in `tests/test_postvak.py`): live IMAP op
  info@ (`SMTP_USERNAME`/`SMTP_PASSWORD`, `STEENHUB_IMAP_HOST`), geen eigen opslag - `verbind`,
  `lijst_recent`, `haal_bericht`, `markeer_gelezen`, `zet_belangrijk`, `haal_bijlage`, `verwijder` (naar
  `\Trash`), `antwoord_velden`, `html_naar_tekst`, `tel_ongelezen`. Bedoeld voor later: automatische
  taken die inkomende mail moeten uitlezen (bv. reacties verwerken). Antwoorden kan via
  `mailer.verstuur_email(..., bcc=[], extra_headers={"In-Reply-To":..})`. Geen nav "Mail", geen
  /mail-routes en geen aandacht-seintje meer. `_volledige_toegang()` in app.py (beheerder, geen
  testaccount) is de toegangscheck die o.a. Kamernet gebruikt.
- `kamerverhuur_scanner/utils.py` — o.a. `is_bunq_iban()`, `straatnaam()` (adres zonder huisnummer) en `volledig_adres()`.
- **Todo** (dec 2026, nav "Todo", route `/todo`, `webapp/templates/todo.html`): any.do-achtige takenlijst in drie
  lijsten (tabs, cookie `todo_lijst`; veld `lijst`, leeg = vastgoed; ook **Kopen** met winkels IKEA/Bouwmarkt/Overig, `aandacht.KOPEN_TAGS`): **Vastgoed** (label = pand, `pand_slug`),
  **Verbouwing** (twee losse lijsten Grote taken | Klusjes, veld `tag` groot/klus, `aandacht.VERBOUWING_TAGS`, cookie `todo_deel`;
  geen labels/blokken, één lijst; taak zonder label = groot; "Naar klusjes"-knop bij bewerken) en
  **Privé** (geen labels, alleen Prioriteit). Opslag: zelfde als de eigen taken (`aandacht.json` -> `taken`; volgorde van de lijst = prioriteit, nieuw =
  bovenaan, afgevinkt = `klaar_op`, max 50 afgerond bewaard). Weergave Prioriteit (blokken Vandaag/Binnenkort/Ooit, veld `wanneer`) of Per pand (cookie
  `todo_weergave`); knop Leegmaken wist afgerond definitief; pandkleur als streepje, pandoverstijgend grijs. Ingedrukt houden = slepen
  (`/todo/<id>/verplaats` met voor/na/pand_slug). Functies in `kamerverhuur_scanner/aandacht.py`.
- **Beperkte toegang** (dec 2026): per gebruiker vinkje "Volledige toegang" (`users.json` -> `volledige_toegang`,
  default aan); een testaccount is altijd beperkt (`User.beperkt`). Beperkt = alleen expliciet aangevinkte panden
  (alle_panden telt niet), per pand Kamers/Huurders/Winstberekening (zonder bewerkknoppen) plus Mail huishouden/Sleutels,
  en een Kansen-tegel; géén Todo; overige ingelogde endpoints sturen terug naar de start (`_beperkte_toegang`, allowlist
  `_BEPERKT_TOEGESTAAN`; openbare pagina's zonder `@login_required` blijven bereikbaar). Mails ongewijzigd.
  Paginaweergaven van beperkte accounts komen in het logboek (alleen leesbaar voor HOOFDGEBRUIKER).
  Todo's zijn per gebruiker (`eigenaar`; oude taken zonder eigenaar = van de beheerder met volledige toegang).
- **Tegels herschikken** (dec 2026): `webapp/static/tegel-slepen.js` = ingedrukt houden + slepen (touch en muis) voor
  een container met `data-volgorde-url` en tegels met `data-sleutel`. Pandkiezer -> `pand_volgorde_opslaan`; grote tegels
  op het pand-dashboard -> `tegel_volgorde_opslaan` (`state.*_tegel_volgorde`, per gebruiker, voor alle panden gelijk).
- **Android-app + telefoonmeldingen** (dec 2026): `android/` = Trusted Web Activity (androidbrowserhelper, geen eigen
  Java-code) die steenhub.nl schermvullend in Chrome opent (`?bron=app` -> cookie `steenhub_app` -> body `in-app`). De
  onderbalk (`.app-balk`) + het menu als ballon rechtsonder gelden op élke telefoon (media query max-width 860px), niet alleen
  in de app; op desktop blijft de bovenbalk. Gebouwd door `.github/workflows/android.yml` op GitHub (niet op de VPS); de ongetekende APK gaat per scp naar de
  VPS en wordt daar ondertekend (`android/teken-op-vps.sh`, sleutel ALLEEN in `deploy/data/app/steenhub.keystore` - niet
  weggooien, anders kan een update niet over de oude heen). Download: `/app`. `/.well-known/assetlinks.json` leest de
  vingerafdruk uit `<state_dir>/app/fingerprint.txt`. Web Push: `kamerverhuur_scanner/push.py` (pywebpush, VAPID-sleutel in
  `<state_dir>/push_vapid.pem`, abonnementen per gebruiker in `push_abonnementen.json`, voorkeuren `users.json` ->
  `push_voorkeuren`), pagina `/meldingen`, service worker `/sw.js` (`webapp/static/app/sw.js`, ook offline-pagina).
  `push.meld(config, soort, titel, tekst, url, pand_slug=...)` naast de bestaande beheerder-mails; alleen volledige toegang.
- **Signalen op tegels** (dec 2026; vervangt de vroegere pagina "Wat vraagt aandacht"): `_pand_signalen()` in
  app.py verzamelt per pand wat aandacht vraagt (achterstand, bankkoppeling, aanzeggen, lege kamer, contract
  loopt af, verwarming hoog/vochtig) uit lokale data. Pand-dashboard: oranje stip + korte tekst op de passende
  tegel (Betalingen/Contracten/Kamers/Verwarming); startpagina: per pandtegel een samenvatting ("1 achterstand ·
  1 leeg"). Geen losse blokken/tabellen meer op het dashboard; "aanzegging afgehandeld" staat op de kamerpagina.
  `Pand.afkorting` (bv. BAU/DOR/MAH/MENK) wordt gebruikt als pandknop in de todo-lijst.
- **Openbaar aanbod zonder huisnummer** (dec 2026): /aanbod-pagina's, de ontvangstbevestiging van een aanmelding
  en de ads-tekstgenerator tonen alleen de straat (`straatnaam`); het volledige adres (met postcode) staat pas in de
  bevestigings-/herinneringsmail van de bezichtiging. Status per kamer (Aanbod beheren): Niet tonen / AVAILABLE
  (groen) / UNDER OPTION (oranje, `Tenant.aanbod_optie`, aanmelden kan nog als reserve) / RENTED (rood).
- `kamerverhuur_scanner/state.py` — kleine JSON-state in `state_dir` (laatste
  resultaat, verzonden mails, winst-geschiedenis, **pand-volgorde per gebruiker**,
  handmatige huuroverzicht-regels).
- **Huuroverzicht** ("bankview", nov 2026): `kamerverhuur_scanner/huuroverzicht.py`
  (pure rekenlaag, los getest) + route `/huur-overzicht` (nav "Huuroverzicht") +
  `webapp/templates/huur_overzicht.html`. Per huurder kale huur/servicekosten/totale
  huur (live uit de Huurders-sheet, dus contract-gedreven), per pand + portefeuille-
  totaal, plus **netto = kale huur − hypotheekrente** (bewust géén andere lasten),
  **jouw aandeel** (netto ÷ aantal eigenaren) en **ICR = kale huur / rente** (groen
  ≥1,25). Hypotheekrente/-last + `aantal_eigenaren` zijn nieuwe `Pand`-velden, in te
  vullen bij "Panden beheren" → komen in **properties.json op de VPS, nooit in git**
  (financiële data). `aantal_eigenaren` leeg = val terug op het account-gebaseerde
  `_aantal_beheerders()`. Handmatige regels (oude huurders / nog niet in de sheet)
  per pand toe te voegen op de pagina zelf (`state.*_huur_handmatig`). Print/PDF-knop
  voor hypotheekverstrekkers. Ook **persoonlijke lening(en)** (bv. familielening)
  per gebruiker (`state.*_persoonlijke_leningen`, `huuroverzicht.PersoonlijkeLening`):
  bedrag + jaarrente% → maandrente, meegeteld in een **totale rentedekking** (alle
  kale huur ÷ álle rentelasten incl. lening) — bewust los van en náást de Domivest-
  ICR getoond (zie §10: een familielening is voor Domivest eigen middelen, niet ICR).
- **Communicatie-/onderhoudsmodule: verwijderd (dec 2026)** - huurderscommunicatie, AI-concepten,
  onderhoudstickets, klusjesmannen, goedkeuringswachtrij, WhatsApp-/Gmail-import en de service
  `mail-inname` werden niet gebruikt en zijn helemaal weggehaald (zie git-historie). Niet terugbouwen
  zonder dat de gebruiker erom vraagt; de site moet simpel en snel blijven.
- **Verwarmingsmodule (Tado)** (nov 2026): monitoring + vriendelijke terugschakeling
  per kamer. Pure lagen los getest: `kamerverhuur_scanner/verwarming_db.py` (SQLite
  `verwarming.db` in state_dir: `zone_config` = ontdekte Tado-zones + door de gebruiker
  gezette koppeling pand/kamer + regel-velden; `sample` = tijdreeks per zone;
  `terugschakeling` = engine-state), `kamerverhuur_scanner/verwarming_regels.py`
  (regel-engine `beslis()`: vanaf plafond elke `interval_min` een `stap` graad eraf tot
  `vloer_temp`, na `na_uren` uur naar `nacht_temp`; `sensor_ok()` negeert onzin-sensorwaarden,
  en een **offline** knop (Tado `link.state`) wordt gemarkeerd + overgeslagen in conclusies/sturing
  (de API blijft dan nl. de laatste bevroren meting teruggeven);
  laat los zodra de huurder zélf lager zet - de fysieke knop blijft dus altijd werken,
  child-lock gebruiken we bewust NIET), `kamerverhuur_scanner/tado_client.py` (OAuth2
  device-flow + refresh, read zones/state, overlay set/clear; alleen urllib). **Tweede
  provider: evohome** (`kamerverhuur_scanner/evohome_client.py`, Honeywell/Resideo via
  de library `evohome-async==1.0.6` - let op: 2.x/3.x eist Python 3.13, image draait 3.12;
  1.0.6 gebruikt al het nieuwe tccna.resideo.com-endpoint). De DB/regels/UI zijn
  provider-neutraal (kolom `provider`, URL's `/verwarming/zone/<provider>/<home>/<zone>`).
  Poll-service `scripts/verwarming_check.py` (compose-service **verwarming-check**, elk
  kwartier Tado **en** evohome uitlezen -> sample; past de regel alleen toe als die per
  zone 'actief' staat, anders puur monitoren). Login op de VPS: Tado via
  `docker compose run --rm verwarming-check python3 -m scripts.verwarming_login` (device-flow,
  token in `<state_dir>/tado_token.json`); evohome via EVOHOME_USERNAME/PASSWORD in app.env
  (eerst checken met `... python3 -m scripts.evohome_login`; token in
  `<state_dir>/evohome_token.json`). Beide tokens **nooit in git**. Web-UI in `webapp/app.py`
  (nav "Verwarming", per pand): overzicht (live + historie + conclusies), koppelscherm
  (zone<->kamer handmatig; meerdere knoppen aan één kamer = zelfde kamernaam), per zone de
  terugschakel-regel (standaard UIT). Env: `TADO_TOKEN_FILE`, `EVOHOME_USERNAME/PASSWORD`,
  `EVOHOME_SKIP_LOCATIES` (namen/id's van te negeren locaties, bv. een verkocht pand),
  `EVOHOME_TOKEN_FILE` (alle optioneel). Zonder ingelogd account slaapt de betreffende
  provider netjes. De evohome-schrijf-/terugschakel-kant is **live getest** (override 13° +
  gegarandeerd herstel op een studio-zone, nov 2026) en werkt; `scripts/evohome_overlay_test.py`
  is dat veilige testscript (naam-check + herstel in een finally).
  **Aanwezigheid + afwezigheid-setback (nov 2026, Fase 1 — alleen thermostaatsignaal):**
  `kamerverhuur_scanner/aanwezigheid.py` (pure: `detecteer_interactie` = huurder raakte
  de thermostaat aan → 'thuis'; `beslis_setback` = na N dagen stil én nog op/boven drempel
  één keer zacht terug naar setback_temp, bv. 20→15, zelf-corrigerend; `status()` →
  thuis/onzeker/afwezig, met haakjes voor Bold + een onbetrouwbaar-vlag) + orchestratie
  `kamerverhuur_scanner/verwarming_poll.py` (door beide poll-paden aangeroepen: interactie
  → aanwezigheid bijwerken → setback beslissen/zetten; terugschakel-regel heeft voorrang).
  DB: `aanwezigheid`-tabel + `setback_*`-kolommen op zone_config (migratie). UI: aanwezigheids-
  badge in het overzicht + per zone een setback-regel (standaard UIT) + de **Verloop-grafiek
  met tijd-as en 24u/5d/maand-knoppen** (venster geldt ook voor de conclusies). **Luchtvochtigheid
  (nov 2026):** Tado levert per zone ook de relatieve luchtvochtigheid mee (`sensorDataPoints.humidity.percentage`);
  die bewaren we in de `sample.humidity`-kolom (migratie zoals bij `online`) en tonen we als
  aparte vocht-grafiek + gem./max-vocht in de conclusies + kolom in de metingen-tabel, mét een
  schimmel-vuistregel (langdurig >~70% RH = risico). **Evohome/Honeywell meet GEEN vocht** (API
  geeft alleen temp + setpoint) → `humidity=None`, en de zone-pagina toont dan netjes "geen vochtdata".
  Setback
  standaard uit → stuurt pas na aanzetten. Op **"Wat vraagt aandacht"** (pandkiezer) een
  seintje bij een kamer die al dagen gemiddeld ≥22° stookt én nog geen terugschakel-regel
  heeft (`verwarming_db.lang_warme_zones`) - hint om er een in te stellen. **Idem een schimmel-seintje**
  (nov 2026): een kamer die ≥3 dagen gemiddeld **≥70% luchtvochtigheid** meet (`verwarming_db.vochtige_zones`,
  los van een terugschakel-regel, alleen Tado want evohome meet geen vocht) → "aanhoudend vochtig, schimmelrisico,
  check ventilatie". **Fase 2 = Bold (slimme sloten)** als tweede
  aanwezigheidsbron + toegangsoverzicht per huurder + historie-dashboard. **Route (nov 2026,
  onderzocht): de gratis consumenten-OAuth-API** — Bold geeft op aanvraag (per mail) een
  **custom OAuth-client gratis** uit; daarmee lees je activaties uit (`api.boldsmartlock.com`,
  OAuth2) en haal je ze **vanaf de VPS op via polling (~30s) of webhook**. Werkt met de
  bestaande Bold Elite + Bold Connect-bridges. **Bold Pro (betaald abonnement, schaalt per slot)
  is hiervoor NIET nodig**; telefoon-notificaties doorsturen ook niet (de VPS pollt zelf).
  Alternatieve relay als het moet: Bold → **Homey Pro** → webhook
  → VPS. We willen in de kern maar één signaal: "huurder X activeerde slot Y op tijdstip T"
  (slot + gebruiker-indien-bekend + tijd + methode). Status: gebruiker heeft Bold gemaild om de
  OAuth-client; wacht op `client_id`/`secret` (+ ik lever een redirect-URI). De haakjes in de
  aanwezigheidslaag staan al klaar (`status(... bold_recent=...)` en de `onbetrouwbaar`-vlag voor
  de kamer met een losse tuinsleutel). Plan: `docs/verwarming-tado-plan.md`.
- **Publieke aanbodpagina** (`/aanbod`, Engelstalig voor expats; geen login). Foto's/video's
  staan **lokaal op de VPS** (`lokale_media.py`, `<state_dir>/media/...`), niet in Drive (service
  account = 0 GB). **Snelheid (nov 2026):** `lokale_media.lees_variant()` maakt per foto een
  verkleinde **WebP**-variant met schijf-cache (verborgen `.cache`-map naast het origineel; eerste
  aanvraag maakt 'm, daarna uit cache — dekt bestaande foto's, geen migratie). Media-route neemt
  `?size=thumb` (500px, grids) / `web` (1600px, detail) en cachet lang+immutable; zonder size =
  origineel. Pillow in requirements. Detailpagina heeft een **lightbox** (klik→fullscreen, prev/
  next/ESC/swipe, geen library). Verzendknoppen gaan in **laadtoestand** (spinner + "even geduld",
  class `js-busy` + globale handler in base.html; de upload-dropzone heeft 'n eigen bezig-state).
  **Branding:** niet-ingelogde bezoekers op een `aanbod`-pagina krijgen een Steenhub-balk + footer
  (base.html `{% set publiek %}`), zodat het als een echte verhuurder/makelaar oogt. **VERHUURD-
  status:** `Tenant.aanbod_verhuurd` (sheetkolom AE, `COL_AANBOD_VERHUURD=31`) = kamer tonen op de
  aanbodpagina maar rood als VERHUURD; wél te bekijken, niet op te reageren (apply→404). Aan te
  zetten op "Aanbod beheren" naast "deze kamer is te huur"; `_publiek_zichtbaar()` = beschikbaar óf
  aanbod_verhuurd. Zo oogt het aanbod voller. `ads.py` = advertentietekst-generator (geen
  Kamernet-API voor particulieren).
- **Kamernet-reacties in Steenhub (gepland, dec 2026):** reacties op Kamernet-advertenties
  uitlezen/filteren (en later beantwoorden/adverteren) via **Playwright-login als de gebruiker
  zelf** (geen API, geen scraping van derden). Login-onderzoek gedaan: `id.kamernet.nl/nl/login`,
  e-mail+wachtwoord, onzichtbare reCAPTCHA blokkeerde een geautomatiseerde poging niet. Nieuw,
  schoon Kamernet-account (e-mail+wachtwoord, `info@steenhub.nl`). **Bewust géén AI/tokens** —
  puur filters die de gebruiker instelt. Draait op de VPS (Chromium-beschikbaarheid checken).
  Chromium draait in een eigen service `kamernet` (`Dockerfile.kamernet`, compose-profiel
  `kamernet`, op afroep). Inlog-rooktest vanaf de VPS geslaagd (dec 2026).
  Volledig plan + bevindingen: **`docs/kamernet-plan.md`**.
  **Live sinds 3-12-2026 (fase "reacties"):** `scripts/kamernet_sync.py` draait in de kamernet-container
  (code read-only ingemount, dus altijd actueel) via **host-cron** `/etc/cron.d/kamernet-sync` ->
  `deploy/kamernet-sync.sh` (elk uur 07-21 UTC, plus elke 5 min alleen als `data/kamernet/ververs`
  bestaat = knop "Nu ophalen"; flock tegen overlap). Leest de paginadata (`__NEXT_DATA__`) van
  "Mijn advertenties" en `mijn-berichten/default?listingID=<id>` -> `kamernet_db.py` (SQLite
  `kamernet.db`). Pagina `/kamernet` (nav "Kamernet", alleen volledige toegang): advertentie <->
  Steenhub-kamer koppelen, reacties filteren (geen geslacht-filter), keuze nieuw/uitnodigen/afgewezen.
  **Automatische eerste reactie** (3-12-2026): per Steenhub-kamer op "Aanbod beheren" (blok
  "Kamernet", alleen volledige toegang): tekst + filters (geslacht, max. leeftijd, student ja/nee,
  uiterlijke verhuisdatum) + knop AAN/UIT (`kamernet_db.auto_reactie`). De sync stuurt het bericht
  eenmalig naar álle reacties (ook die van vóór het aanzetten) die aan een gekoppelde advertentie hangen en
  aan de filters voldoen (alleen wie aantoonbaar niet past valt af; ontbrekend gegeven = wel sturen; profielvelden
  worden bij een update niet door leeg overschreven); versturen = gesprek openen, textarea
  `message` + "Verstuur", daarna controleren in `conversationDetailsResponse` (senderUserID = eigen
  UserID). Max 3 pogingen per reactie, fout zichtbaar op /kamernet. `{voornaam}` wordt ingevuld.
  Géén URL in Kamernet-berichten (geblokkeerd): "steenhub.nl/aanbod" als tekst.
  Nog te bouwen: activeren/inactiveren met nieuwe datums/prijs
  (`supplyflow/cra-availability` / `cra-rentalprice`). Let op: inactiveren stuurt Kamernet zelf een
  automatisch bericht aan alle reageerders; een wizardstap openen slaat meteen op.

### kansen.steenhub.nl (`kansen_site/`, package `rotterdam_scanner/`)
- `rotterdam_scanner/investering.py` — **rekentool-model** (`bereken_rekentool`,
  `RekenUitgangspunten`, `RekenResultaat`): taxatie voor/na, leenbaar, verhoogbaar,
  "aan te tonen eigen middelen", **ICR vóór/ná ophoging** (norm 1,25).
- `rotterdam_scanner/domivest_rente.py` + `rente_update.py` — scrapet de
  Domivest-verhuurhypotheekrente; houdt een **eigen bron-van-waarheid**
  (`domivest_rente_state.json`) los van het door de gebruiker bewerkbare renteveld;
  mailt alleen bij een échte wijziging op de Domivest-site. Rentegrafiek-historie
  in `rente_historie.json`.
- `kansen_site/app.py`, `kansen_site/templates/berekening.html`,
  `kansen_site/static/berekening.js/.css`, `kansen_site/rapport_pdf.py` (PDF-export).
- `rotterdam_scanner/mailer.py` — uitgaande mail; **stille BCC** naar
  de beheerder (in SMTP-envelope, niet in headers).

---

## 5. Google / bunq / Drive-architectuur (belangrijk)

> **GROTE WIJZIGING (nov 2026): steenhub.nl draait NIET meer op Google Sheets.**
> Alle gegevens (panden + per pand de kamers/huurders, betaalhistorie, aanmeldingen,
> bezichtigingen, vertrokken huurders) staan nu in een **eigen SQLite-hoofddatabase**
> `steenhub.db` in `state_dir` (het blijvende `/app/data`-volume). Dit maakte een einde
> aan de Sheets-quota-500's (zie de historische les hieronder), de traagheid en de
> instabiliteit. Google wordt alléén nog gebruikt voor **Drive** (documenten/back-up).
> - **`kamerverhuur_scanner/db.py`** = verbinding + schema (idempotente migraties) +
>   panden-opslag (`laad_panden`/`zet_pand`/`verwijder_pand`). `laad_panden` valt terug
>   op het oude `properties.json` zolang de panden-tabel nog leeg is (transitie-vangnet;
>   zodra er panden in de DB staan is de DB leidend en mag properties.json weg).
> - **`kamerverhuur_scanner/db_client.py`** = `DbClient(config, pand)`, een **drop-in
>   vervanger van de oude SheetClient** (exact dezelfde methodes/retourtypes). De app,
>   runner en scripts importeren 'm als `DbClient as SheetClient`, dus alle
>   `SheetClient(config, pand)`-aanroepen bleven ongewijzigd. `Tenant.row_index` = de
>   DB-primary-key (`huurders.id`), zodat de bestaande update-flows blijven werken.
>   Nieuw: `voeg_kamer_toe()` / `verwijder_kamer()` voor het grid.
> - **Bewerkbaar grid**: `/pand/<slug>/huurders/grid` (knop "Bewerken (grid)" op de
>   Huurders-pagina en "Huurders (grid)" bij Panden beheren) - spreadsheet-achtig,
>   inline bewerken + rijen toevoegen/verwijderen, vervangt het met de hand bewerken
>   van de oude Google Sheet. Diepe contractvelden blijven ongemoeid (die bewerk je op
>   de huurder-detailpagina); een huurderwissel (met archivering) doe je via
>   Huurders → bewerken of een nieuw contract, niet in het grid.
> - **Eenmalige migratie**: `scripts/migreer_naar_db.py` leest properties.json + alle
>   pand-sheets (via de oude gspread-`SheetClient`) en vult de DB. Draai op de VPS:
>   `docker compose exec app python3 -m scripts.migreer_naar_db` (met `--droog` om eerst
>   te tonen, `--opnieuw` om de DB eerst leeg te maken). De Sheets blijven onaangeroerd
>   als back-up (er wordt alleen gelezen). Draai dit **direct na de uitrol** - tussen
>   uitrol en migratie toont de app wél de panden (file-fallback) maar nog geen huurders.
> - De DB is **volledig in de sandbox testbaar** (SQLite, geen externe deps): zie
>   `tests/test_db_client.py`. `gspread` blijft in requirements, puur voor de migratie.
>
> Onderstaande Sheets-architectuur is historisch (back-up + migratie), niet meer de
> live gegevensbron van steenhub:

- **Google Sheets** = via **service account** (`gspread`), per sheet-ID. Elke sheet
  moet gedeeld zijn met het service-account-adres (`client_email` uit
  `google-service-account.json`). `service_account_email()` toont dat adres.
  **Sporadische 500 = Sheets `APIError [429]: Quota exceeded - 'Read requests per minute per
  user'`** op `get_all_values()` (bevestigd via de prod-logs, nov 2026; NIET de auth). Google
  staat ~**60 leesverzoeken/min per service-account** toe; elke paginaweergave leest de sheet(s),
  dus onder belasting (veel pagina's/refreshes + achtergrondtaken, alles via hetzelfde service-
  account = één "user") → 429 → 500. **DE echte fix = de leeslimiet verhogen in Google Cloud
  Console** (het project van het Sheets-service-account → APIs & Services /
  IAM & Admin → Quotas → filter `sheets.googleapis.com` → "Read requests per minute per user" →
  increase aanvragen). Code houdt het bewust **simpel: verse client + open + lezen per request,
  GEEN retry/cache** (zie de lessen hieronder). **DRIE lessen (nov 2026, elk los een storing — niet
  herhalen):**
  (1) **GEEN lock róndom de netwerk-open + GEEN warm-up-thread:** worker blokkeerde op de lock die
  de trage koude warm-up vasthield → gunicorn `--timeout 120` → crash-loop → login óók plat.
  (2) **De gspread-client NIET cachen:** een gecachet, gefaald credential-object bleef falen →
  persistente 500 op álle Sheets-pagina's. Verse client per request herstelt vanzelf.
  (3) **NIET retryen op een 429:** een retry is zelf ook een leesverzoek, dus retryen vreet het
  minuut-budget verder op → zelfversterkende quota-uitputting (alles blijft 429). Bij een rate-
  limit: minder lézen (quota omhoog, of de sheetdata kort cachen MET invalidatie-op-write), niet
  retryen. **Dus voor dit probleem: geen codewijziging, maar de quota omhoog.**
- **Drive (documenten/contracten)** = via **rclone** op de eigen Google-login van de
  gebruiker (2 TB). Mappen: `Steenhub <pandnaam>/` (Huidige/Oude huurders), plus
  `Steenhub getekende documenten`. rclone-config (token) in `/app/data/rclone.conf`
  (`RCLONE_CONFIG`), remotenaam `gdrive`, `RCLONE_REMOTE=gdrive:<hoofdmap>` — overleeft
  deploys (ligt in het `./data`-volume).
- **rclone draait sinds okt 2026 op een EIGEN Google-OAuth-client** (Google Cloud-project
  `steenhub-drive2`, Desktop-app-client, consent screen **External + In production**), niet
  meer op rclone's gedeelde `client_id` (die wordt "ergens in 2026" uitgezet). Production is
  nodig: in *Testing* verlopen de Drive-tokens na 7 dagen. De eigen `client_id`/`client_secret`
  staan in de Console (project `steenhub-drive2`) en in `rclone.conf` — **nooit in git**.
  Opnieuw koppelen = `docker compose exec -it app rclone config` → edit `gdrive` → client_id/
  secret invullen → "Use auto config?" **n** (VPS heeft geen browser) → de getoonde
  `rclone authorize "drive" "..."` op een toestel mét browser draaien (bv. Termux op Android)
  → JSON terugplakken. Zie README §rclone.
- **Drive-mapnaam = letterlijk `Steenhub <pand.naam>`** (afgeleid van de *wijzigbare* pandnaam,
  niet van de vaste slug — zie `drive_sync.pand_root`). Een pand hernoemen in de app hernoemt
  daarom sinds okt 2026 ook de Drive-map automatisch mee (`drive_sync.hernoem_pand_map`, vanuit
  `pand_bewerken`); vóór die fix "weesde" een hernoeming de hele map (WWSO-rapporten/huurders
  onvindbaar). Handmatig een pandnaam wijzigen? Hernoem dan óók de Drive-map mee.
- **Drive-mapstructuur per pand (opgeschoond dec 2026, zo verwacht de code het):**
  `Steenhub <pandnaam>/Huidige huurders/<naam exact als in de DB>/` (plat: contract + ID +
  inkomen + inschrijving direct in de map, géén submappen), `Oude huurders/<naam>/`, en
  `wwso/<jaar>/<kamernaam>.pdf` (map in kleine letters, bestandsnaam = de Engelse kamernaam, mét `.pdf`).
  Handmatig ingevoegde oude contracten heten `Huurcontract getekend - <naam> (<tekendatum>).pdf`.
  Ongetekende concepten en de oude bronmappen (o.a. `Vóór steenhub documentatie/`, oude
  huurcontract-/ID-mappen, niet-gekozen WWSO-varianten) staan in de hoofdmap **`Archief/`**,
  niet in de huurdersmappen. In een huurdersmap staat dus alleen de getekende versie.
- **Getekend contract → Drive** (`_rond_ondertekening_af`): PDF naar `Huidige huurders/<huurder_naam>/`.
  Faalde vroeger **stil** (alleen logregel; zo raakte er één kwijt bij de rclone-omzetting van
  25-10-2026). Sinds dec 2026: bij een mislukte upload (mits Drive ingesteld) of mislukte PDF een
  mail aan de beheerder, en op de Contracten-pagina bij elk getekend contract een knop
  **"Naar Drive zetten"** (`contract_naar_drive`, overschrijft dezelfde bestandsnaam).
- **WWSO-rapporten** staan per pand in `wwso/<jaartal>/<kamernaam>.pdf` (relatief t.o.v. de
  pand-hoofdmap) en worden als bijlage bij het concept-contract gevoegd (`webapp/wwso.py`).
  rclone/Drive-paden zijn **hoofdlettergevoelig**: de map moet exact `wwso` heten (niet `WWSO`).
- **Waarom die splitsing:** het service account heeft **0 GB eigen Drive-opslag**
  (`storageQuotaExceeded`), dus het kan zelf geen bestanden/sheets bezitten. Daarom
  is "nieuw pand → sheet aanmaken" **half-automatisch**: gebruiker maakt zelf een
  lege sheet + deelt 'm met het service account; de app bouwt dan de tabbladen/kopjes.
- **bunq:** betalingen worden alleen uitgelezen voor panden met een **bunq-IBAN**
  (`Pand.heeft_bunq_rekening` / `is_bunq_iban()`, bankcode `BUNQ`). Panden met een
  andere bank (bv. een Rabo-rekening) slaan de automatische betaalcontrole/lastenscan
  netjes over (geen fout); betalingen handmatig bijhouden.

---

## 6. Testomgeving-beperkingen (sandbox)

In de Claude-sandbox bouwen/installeren sommige dependencies niet:
- **`bunq_sdk`** (wheel bouwt niet) en **`xhtml2pdf`** (conflict met systeem-
  `cryptography`). Daardoor zijn de tests die `webapp.app` importeren hier **niet te
  draaien** — die draaien wel in CI/productie.
- `gspread`, `flask`, `flask_login`, `anthropic`, `pymupdf` zijn soms wél los te
  pip-installen om deeltests te draaien.
- Praktijk: logica zo schrijven dat de **pure delen los testbaar** zijn (fakes),
  bv. `bouw_sheet_structuur` werkt op een gspread-achtig object; `is_bunq_iban`,
  `sorteer_op_volgorde`, rekentool-functies hebben geen externe deps.

---

## 7. Conventies / afspraken

- **Branch-gebruik:** ontwikkel elke app op zijn eigen deploy-branch (zie §2).
  Niet pushen naar andere branches zonder expliciete toestemming. Geen PR's tenzij
  gevraagd.
- **Secrets:** alleen als VPS-env, nooit committen of in chat plakken.
- **Commit-attributie** (chat-afspraak): eindig commits met
  `Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>` en
  `Claude-Session: <sessielink>`. **Nooit** een model-identifier in commits/PR's/code.
- **GitHub** via de MCP-tools (`mcp__github__*`) of `gh api`.
- Taal richting gebruiker: Nederlands.
- **Mailteksten zonder streepje als leesteken** (" - ", "–", opsommingsstreepjes): oogt als AI. Gebruik ":", ",", een punt of "•"; tijden als "14:00 to 14:15".

---

## 8. Domeinkennis — WWSO (woningwaardering onzelfstandige woonruimte, per 1-7-2024)

Voor kamerverhuur. **Gedeelde voorzieningen worden gedeeld door het aantal kamers met
toegang** → delen-en-weer-optellen verandert het huis­totaal niet (alleen de
verdeling). Totaal verhoog je door méér/betere voorzieningen, niet door anders te delen.

- **Buitenruimte:** privé = **2 + 0,35/m²** (max 15, geen min. maat); gedeeld =
  **0,75/m² ÷ aantal kamers** (huis­totaal = 0,75 × m²). Max 15 punten (privé+gedeeld
  samen) per kamer. → Een gedeelde tuin levert voor realistische maten (≥~5 m²) meer
  op dan privé-aan-1 (hogere /m² + geen cap-verlies).
- **Overige ruimten / bergruimte / fietsenstalling:** **0,75/m²** (÷ kamers indien
  gedeeld). Aparte categorie van buitenruimte → m² onder een schuur telt niet meer als
  tuin, maar wel als berging (per saldo gelijk bij 0,75 vs 0,75 gedeelde tuin).
- **Gedeelde vertrekken** (keuken/woonkamer/gang): **1/m² ÷ kamers**.
- **Sanitair** (gedeeld ÷ aantal kamers): douche **3**, bad **5**, bad/douche **6**;
  wastafel **1** (brede/2-persoons ≥70 cm **1,5**); toilet apart **3** / in badkamer
  **2** / hangtoilet apart **3,75** / hangtoilet badkamer **2,75**.
- **Monument/gezicht:** **rijksmonument = +10 punten/kamer** (contracten ≥1-7-2024);
  **beschermd stads-/dorpsgezicht = +5% opslag op de max huur** (bouwjaar <1965, geen
  andere monumentopslag). **Niet combineerbaar.** Let op: een rijksmonument beperkt
  verbouwing/isolatie sterk → vaak net-negatief voor een strip-naar-kamers-plan.
- **Puntprijs:** ~€6/punt/maand (indicatief; jaarlijks indexeren — verifiëren).
- **Te verifiëren:** exacte /m²-waarde van de eigen (privé) kamer-oppervlakte.

Bron: Huurcommissie beleidsboek WWSO; Stb. 2024/194.

---

## 9. Domeinkennis — Rotterdam opkoopbescherming & kamerverhuurvergunning

**Opkoopbescherming (zelfbewoningsplicht):** geldt in 16 wijken voor woningen met een
WOZ tot de grens die Rotterdam elk jaar per 1 januari gelijk zet aan de **NHG-grens**
(2025 €450.000, 2026 €470.000, **2027 €500.000**; getoetst op de WOZ bij inschrijving van
de leveringsakte). De kansen-zoeker leest de grens uit `OPKOOPBESCHERMING_WOZ_GRENS` in
`deploy/fundazoeker.env` (VPS): elk jaar bijwerken + kansen-services `up -d`. 4 jaar
zelfbewoningsplicht; verhuur alleen met vergunning; boete tot €21.750. 16 wijken:
Bergpolder, Blijdorp, Bloemhof, Carnisse, Groot-IJsselmonde, Hillegersberg-Zuid,
Hillesluis, Kralingen-Oost, Kralingen-West, **Het Lage Land**, Middelland, Nieuwe
Westen, **Oud-Charlois**, Oud-Mathenesse, Rubroek, Tarwewijk.
Bron: rotterdam.nl/opkoopbescherming.

**Kamerverhuur / omzettingsvergunning** (Verordening samenstelling woningvoorraad
2025, art. 2.2.x):
- **Vergunningplicht vanaf 3 bewoners.** 3 bewoners = licht regime (telt niet mee voor
  de 50 m-norm, geen extra eisen).
- **4+ bewoners = volledige toets:** min. **18 m²/persoon**; niet in een
  **nulquotumgebied**; **50 m-norm** (afstand tot een andere 4+-kamerverhuurvergunning,
  gemeten **BAG-coördinaat tot coördinaat**; alléén 4+-vergunningen tellen, 3-persoons
  niet); **uitsluitend verhuur aan studenten** (art. 2.2.4).
- **Nulquotumgebieden** (géén vergunning): Bergpolder, Carnisse, Kralingen Oost/West,
  Oud Mathenesse, Struisenburg, Tarwewijk.
- Praktische dreigingsanalyse bij een 50 m-ring: alleen buren die (a) binnen 50 m
  liggen én (b) zelf buiten alle bestaande 4+-cirkels vallen én (c) te koop/te pakken
  zijn, kunnen je voor zijn. Snelheid van je eigen aanvraag is de grootste mitigatie.
- Officiële kamerverhuurkaart toont per stip de vergunning (3 of 4 personen,
  besluitdatum) met 50 m-cirkel.

**Voorkeursrecht (Wvg / Omgevingswet):** rust op een perceel als ingeschreven in
kadaster/WKPB; getoetst door de notaris. Staat **niet** op Domivest's uitsluitingslijst.
Rotterdam vestigt het vooral bij grote herontwikkeling (bv. Feyenoord City), niet in
rustige woonwijken.

---

## 10. Domeinkennis — Domivest acceptatiegids (verhuurhypotheek, gedistilleerd)

(Uit de gids okt 2020; PDF niet in repo — in Drive bewaren. Verifieer bij een recentere
versie.)
- **Niet-toegestane onderpanden** o.a.: pand met **bezwarend kettingbeding**; pand met
  **beperkende zakelijke rechten voor de hypotheekhouder**; woning waarvoor de gemeente
  een **sloop/handhaven-afweging** heeft gemaakt; beslag; hypotheek t.g.v. derden;
  vruchtgebruik/recht van gebruik-bewoning; recreatiewoning; woning op bedrijventerrein;
  vervuilde grond; coffeeshop/growshop e.d. **Een gemeentelijk voorkeursrecht staat NIET
  op de lijst.**
- Woonbestemming vereist; combinatiepand mag, residentieel ≥80% van de waarde
  (commerciële huur telt niet mee in ICR/DSCR).
- **Geen eigen bewoning**; geen verhuur aan familie 1e/2e lijn.
- **Kamerverhuur:** alle benodigde vergunningen aanwezig; taxateur toetst
  huidig/verwacht gebruik aan gemeentebeleid.
- **Taxatie** door Domivest-goedgekeurde taxateur, Domivest is opdrachtgever; initiële
  taxatie max 6 maanden oud.
- **Familielening ≥ €20k:** getekende leningsovereenkomst + ID's + herkomst-onderbouwing
  geldgever + **per bank overgemaakt** (geen cash). Max 3 schenkingen/leningen per
  aanvraag; schenking vrij van last/tegenprestatie. **Geen verplichte leningsvorm**
  (niet per se direct-opeisbaar/achtergesteld).
- **ICR = huurwaarde / rente** (bruto, géén kostenafslag — die 70%/opex hoort in een
  netto/DSCR-berekening, niet in de ICR). Verfijningen (bevestigd AV juli 2025 +
  hypotheekgids, nov 2026):
  - **Norm ICR ≥ 1,25**, en **ná aflossing niet lager dan vóór aflossing** (AV juli
    2025). **Kamerverhuur: ICR ≥ 1,5 (150%)** (hypotheekgids) — strenger dan de 1,25.
  - **Huurwaarde = het mínimum van (i) de getaxeerde huurwaarde en (ii) de werkelijke
    kale huur** uit het contract (contracthuur boven taxatie telt niet mee).
  - **Toetsrente = max(5-jaarsrente, werkelijke rente)** op aanvraagmoment — de ICR
    wordt dus op een vaak iets hógere rente getoetst dan je werkelijk betaalt.
  - Een **familielening telt NIET in de ICR**: dat is voor Domivest **eigen middelen**
    (verlaagt juist de lening → hógere ICR). Wel Wwft-herkomst aantonen (getekende
    overeenkomst + per bank). Normen (indicatief): DSCR-vloer ~1,05; ICR-comfort ~175%;
    DSCR-comfort ~125%. LTV max 80%, min €100k/onderpand, alleen professionele partijen.

---

## 11. Domeinkennis — fiscaal / financiering (algemene regels, geen persoonsdata)

- **6%-norm familielening** (art. 15 Successiewet / HR 2016): rente onder 6% — of
  renteloos-direct-opeisbaar — creëert een jaarlijkse rentevoordeel-schenking. Veilig:
  ≥6% met boetevrije vervroegde aflossing.
- **Box 3 verhuur:** rente is **niet aftrekbaar** (geen renteaftrek zoals box 1 eigen
  woning).
- Schenkvrijstellingen (indicatief, **jaarlijks indexeren/verifiëren**): ~€6.700
  ouder-kind per jaar; ~€32k eenmalig verhoogd (18–40 jaar).
- Wwft: herkomst eigen middelen aantoonbaar, via bank.

---

## 12. Rekentool-model (kansen) — kernformules

- `taxatie_voor = koopsom × taxatieverhouding_voor`
- `taxatie_na = (kale_huur_pm × 12) / BAR`
- `leenbaar = LTV × taxatie` (voor/na)
- `verhoogbaar_met = leenbaar_na − leenbaar_voor`
- **Aan te tonen eigen middelen** = `in te brengen bij passeren`
  (= koopsom + OVB + kosten koper − leenbaar_voor) + `6 mnd financieringslasten
  verbouwing` + `3 mnd leegstandsrente`. Verbouwkosten lopen via **bouwdepot** → tellen
  hier NIET mee (verlagen wel "opname liquiditeit na verbouwing").
- **ICR** (groen ≥1,25, rood eronder): vóór ophoging = (⅓ × kale huur) / rente op lening
  vóór verhoging; ná ophoging = volle kale huur / rente op lening ná verhoging.
- OVB en rente komen uit de losse invoervelden → wijzigingen werken automatisch door.

---

## 13. Documentenopslag (bestanden die de gebruiker uploadt)

**Aanbevolen huis: Google Drive** (de app gebruikt 'm al via rclone), niet de git-repo.
PDF's van koopovereenkomsten, taxaties, huurcommissie-docs, de Domivest-acceptatiegids,
meetrapporten, energielabels e.d. horen daar — gestructureerd per pand of in een map
`Steenhub documentatie`. Claude kan Drive lezen via de Google-Drive-MCP wanneer nodig.

In dit bestand houden we alleen een **index + gedistilleerde feiten** bij, niet de
bestanden zelf (repo blijft schoon, geen gevoelige data in git).

**Index (aanvullen):**
- Domivest-acceptatiegids (okt 2020) — regels gedistilleerd in §10. PDF: in Drive zetten.
- Huurcommissie WWSO-beleidsboek — regels in §8.
- (Per pand: koopovereenkomst, taxatie, energielabel, meetrapport, vragenlijst B — in de
  Drive-pandmap.)

---

## 14. Onderhoud van dit bestand

- Werk bij zodra iets structureels verandert; verwijder verouderde info.
- Houd persoonlijke/financiële/derden-data eruit (zie kop).
- Bevestig en vul de gewicht/opdracht/rommel-rijen in §2 aan.
- Normen/bedragen in §8–§11 jaarlijks verifiëren (puntprijs, WOZ-grens, vrijstellingen).
