# Overdracht naar de VPS-sessie (start hier)

> Geschreven 2026-12-02 in de cloud-sessie, als volledige overdracht naar de
> Claude-sessie die nu **op de VPS** draait (`/opt/kamerverhuur-scanner`, via
> `claude remote-control`, bestuurd vanaf de telefoon). Dit document knoopt alles
> aan elkaar; het **dupliceert `CLAUDE.md` bewust niet** (anders lopen versies uit
> elkaar). **Geen secrets hierin** — die horen in `app.env`/Actions-secrets.

## 0. Lees in deze volgorde

1. **`CLAUDE.md`** — dát is het volledige projectgeheugen: alle apps/subdomeinen →
   map → branch (§2), deploy & server (§3), waar-zit-wat per app (§4), Google/bunq/
   Drive-architectuur (§5), sandbox-beperkingen (§6), conventies (§7), en de
   domeinkennis WWSO/opkoopbescherming/Domivest/fiscaal (§8–§13). **Begin daar.**
2. **Dit document** — de deploy-/VPS-realiteit + wat `CLAUDE.md` nog niet goed heeft.
3. **`docs/kamernet-plan.md`** — het lopende Kamernet-project + login-bevindingen.
4. Overige `docs/` (bv. `docs/communicatie-onderhoud-plan.md`, `docs/verwarming-tado-plan.md`).

## 1. Applandschap in één oogopslag

De repo bevat op **elke deploy-branch de volledige boom**; per subdomein draait een
andere map/branch (zie `CLAUDE.md` §2 voor de volledige tabel). Kort:

| Subdomein | Map | Branch | Status in dit document |
|---|---|---|---|
| **steenhub.nl** (hoofd-app) | `webapp/` + `kamerverhuur_scanner/` | `claude/student-housing-rent-tracker-u2fb2f` | **Dit is de branch die op de VPS in `/opt` staat.** Volledig gedocumenteerd in CLAUDE.md §4. |
| **kansen.steenhub.nl** | `kansen_site/` + `rotterdam_scanner/` | `claude/rotterdam-property-scraper-impfg0` | Eigen branch + eigen deploy (zie §2). CLAUDE.md §4. |
| **gewicht.steenhub.nl** | ? | vermoedelijk `claude/weight-tracking-portal-x3phgn` | **ONBEVESTIGD — zit in een andere chat. Niet door mij geverifieerd. Bevestig vóór je eraan werkt.** |
| **opdracht.steenhub.nl** | ? | ? | **ONBEVESTIGD — andere chat.** |
| **rommel.steenhub.nl** | ? | ? | **ONBEVESTIGD — andere chat.** |

Eerlijk: ik ken alleen steenhub en kansen uit eerste hand. De rest staat in
CLAUDE.md §2 óók als "vermoeden"; behandel die zo en vraag de gebruiker om
bevestiging voor je iets aanraakt.

## 2. Auto-deploy — hoe het echt werkt

**Steenhub (deze branch):** er is auto-deploy via GitHub Actions.
`.github/workflows/deploy.yml` triggert op **push naar
`claude/student-housing-rent-tracker-u2fb2f`** (en handmatig via
`workflow_dispatch`). De job SSH't naar de VPS (secrets `DEPLOY_SSH_KEY`
base64, `DEPLOY_HOST`, `DEPLOY_USER`) en doet op de server:

```
cd /opt/kamerverhuur-scanner
git fetch origin <branch>
git checkout <branch>
git reset --hard origin/<branch>          # <-- LET OP
cd deploy
docker compose build app dagelijkse-check winst-snapshot mail-inname verwarming-check
docker compose up -d   <dezelfde services>
```

> ⚠️ **Kritieke valkuil voor deze VPS-sessie:** de deploy doet
> `git reset --hard origin/<branch>` op **exact de map waarin deze sessie werkt**
> (`/opt/kamerverhuur-scanner`). Dus: **elke deploy gooit niet-gecommitte lokale
> wijzigingen in die map weg.** Werkwijze hier: **altijd committen + pushen**,
> nooit leunen op ongecommitte lokale staat. En wees voorzichtig met van branch
> wisselen in `/opt` — de volgende steenhub-deploy reset 'm toch terug naar de
> steenhub-branch.

**Kansen:** heeft een **eigen branch** (`...rotterdam-property-scraper-impfg0`) met
een **eigen deploy-workflow op díé branch** (niet zichtbaar vanaf de steenhub-branch,
want elke branch heeft z'n eigen `.github/workflows/`). Volgens CLAUDE.md §3 bouwt
die de fundazoeker/kansen-services vanaf een remote git-context met een kortlevend
token. Wil je aan kansen werken: dat is een losse branch/flow.

**Gewicht/opdracht/rommel:** deploy onbekend (andere chats). Niet aannemen.

**Build-discipline (2 GB-VPS) — uit CLAUDE.md §3, belangrijk:** push één branch
tegelijk en wacht tot de Actions-run groen is; **nooit** meerdere deploys kort na
elkaar; **geen** `--no-cache` en niet álle services tegelijk herbouwen (dat vrat het
geheugen op en legde de hele VPS plat). Herstel bij een platte VPS = harde reboot via
het Strato-paneel; containers staan op `restart: unless-stopped` en komen vanzelf
terug op de laatste werkende images.

## 3. Deployen VANUIT deze VPS-sessie — opzetten

Deze sessie draait óp de deploy-target, maar om de normale flow te gebruiken moet 'ie
naar GitHub kunnen **pushen** (push → Actions → deploy). Twee opties:

1. **Aanbevolen — push-auth instellen** zodat `git push` werkt (dan triggert de
   bestaande auto-deploy). Opties: `gh auth login` (de CLI `gh` is hier nog niet
   geïnstalleerd — de statusbalk meldde "install gh for PR status"), of een Git
   credential helper / personal access token met repo-push-rechten. **Secret nooit
   in git/CLAUDE.md.** Daarna: committen → pushen → Actions rolt uit.
2. **Direct deployen op de VPS** (omdat je al op de box zit): `cd /opt/kamerverhuur-scanner/deploy`
   en handmatig `docker compose build … && docker compose up -d …` met de steenhub-
   services. Dan nog steeds netjes committen+pushen voor de git-historie, anders
   reset de volgende Actions-deploy je lokale werk weg (zie §2).

**VPS-toegang checken** = feitelijk: kan deze sessie lezen/uitvoeren in
`/opt/kamerverhuur-scanner`, draait `docker compose ps` de services, en is er
push-auth. (Shell-toegang heeft 'ie al, want 'ie draait er lokaal.)

## 4. VPS-feiten (kort; detail in CLAUDE.md §3)

- Strato VPS Linux S, Ubuntu 24.04, **2 vCPU / 2 GB RAM / 90 GB** — klein. ~1,2 GB
  steady-state aan containers. **4 GB swapfile** als vangnet.
- Projectmap: **`/opt/kamerverhuur-scanner`**, docker compose in `deploy/`.
- SSH: `root@85.215.78.192` (publiek A-record, geen geheim; sleutel wél geheim).
- Reboot/herstel via **strato.nl-paneel** (NOOIT "Opnieuw installeren").
- **Chromium/Playwright voor Kamernet moet nog op de VPS** — checken of het app-image
  of de host het heeft; zo niet een eigen service/installatie (let op geheugen).

## 5. Secrets (nooit in git/chat)

- VPS-env: `app.env` (steenhub) / `fundazoeker.env` (kansen) in het `deploy/`-deel;
  plus het `./data`-volume (rclone.conf, tokens).
- GitHub Actions: `DEPLOY_SSH_KEY`, `DEPLOY_HOST`, `DEPLOY_USER`.
- Kamernet-login (nieuw account, `info@steenhub.nl`): komt in `app.env` op de VPS.
- Zie CLAUDE.md §5 voor Google/bunq/Drive (SQLite-hoofd-DB `steenhub.db`; Google nog
  alleen voor Drive via rclone).

## 6. Recente staat (2026-12-02)

Vandaag live gegaan op de steenhub-branch (alles groen uitgerold):
- Bezichtiging-overzichtsmail: afgezegden (rode knop) vallen eruit; eindtijd bij
  "voorstel maken" optioneel.
- **"Herinnering sturen"**-knop per dag op Ingeplande bezichtigingen (reminder met
  alleen een rode afzeg-knop, BCC naar beheerder).
- **"Huisgenoten inlichten"**-knop per dag (voorgevulde, bewerkbare mail naar de
  huidige bewoners: naam vertrekker + tijdvak + aantal → "mail het hele huishouden").

Lopend project: **Kamernet-reacties in Steenhub** — zie `docs/kamernet-plan.md`.
Geparkeerd (taak #32 in de oude sessie): `state.py` JSON-bestanden → SQLite-DB.

## 7. Startchecklist voor deze VPS-sessie

1. Zorg dat `/opt/kamerverhuur-scanner` op de steenhub-branch staat en up-to-date is
   (`git status` / `git branch`, dan pullen/`fetch`+`reset` naar
   `origin/claude/student-housing-rent-tracker-u2fb2f`). Pas daarna is dit document +
   de bijgewerkte `CLAUDE.md` op schijf aanwezig.
2. Lees `CLAUDE.md` volledig (het echte geheugen), dan dit document, dan
   `docs/kamernet-plan.md`.
3. Zet **push-auth** op (§3) en verifieer de **auto-deploy** (een kleine, veilige
   commit pushen en kijken of de Actions-run groen wordt — maar houd je aan de
   build-discipline: één branch, wachten op groen).
4. Bevestig VPS-basis: `docker compose ps` in `deploy/`, schijf/geheugen ok.
5. Daarna verder met het Kamernet-plan (nieuw account + `app.env` + login-test).

## 8. Eerlijke open punten / wat ik NIET zeker weet

- gewicht/opdracht/rommel: map, branch én deploy onbekend (andere chats). Niet gokken.
- Of de VPS al Chromium heeft voor Playwright.
- Of het nieuwe Kamernet-account bij de eerste login een apparaat-/mailverificatie
  vraagt (pas bij de echte login te zien).
- Push-auth vanaf de VPS is nog niet ingericht.
