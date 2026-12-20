"""Opslag van Kamernet-advertenties en -reacties (SQLite `kamernet.db` in state_dir).

Pure laag, los testbaar (geen browser/netwerk). Gevuld door scripts/kamernet_sync.py
(draait in de `kamernet`-container met Chromium), gelezen door de webapp (/kamernet).

- `advertentie`: één rij per Kamernet-advertentie (listing-id), plus de door de
  gebruiker gezette koppeling naar een Steenhub-pand/kamer.
- `reactie`: één rij per Kamernet-gesprek (conversation-id) met de vaste velden die
  Kamernet onder elke reactie zet (leeftijd, beroep, verhuisdatum, ...), plus de
  keuze van de gebruiker (nieuw / uitnodigen / afgewezen). Een sync overschrijft die
  keuze nooit.
"""
from __future__ import annotations

import html
import re
import sqlite3
from dataclasses import dataclass
from datetime import date
from pathlib import Path

DB_NAAM = "kamernet.db"

KEUZES = ("nieuw", "uitnodigen", "afgewezen")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS advertentie (
    listing_id INTEGER PRIMARY KEY,
    titel TEXT,
    straat TEXT,
    huisnummer TEXT,
    toevoeging TEXT,
    prijs REAL,
    oppervlakte INTEGER,
    status_id INTEGER,
    aantal_reacties INTEGER,
    aantal_views INTEGER,
    pand_slug TEXT,
    kamer TEXT,
    laatst_gezien TEXT
);
CREATE TABLE IF NOT EXISTS reactie (
    conversation_id INTEGER PRIMARY KEY,
    listing_id INTEGER,
    voornaam TEXT,
    achternaam TEXT,
    tekst TEXT,
    datum TEXT,
    verblijfsduur TEXT,
    verblijf_maanden INTEGER,
    geslacht TEXT,
    leeftijd INTEGER,
    beroep TEXT,
    talen TEXT,
    huisdieren TEXT,
    verhuisdatum TEXT,
    personen INTEGER,
    match_score INTEGER,
    gelezen INTEGER,
    eerst_gezien TEXT,
    keuze TEXT NOT NULL DEFAULT 'nieuw',
    keuze_op TEXT,
    bericht_verzonden_op TEXT
);
CREATE TABLE IF NOT EXISTS auto_reactie (
    pand_slug TEXT NOT NULL,
    kamer TEXT NOT NULL,
    tekst TEXT,
    geslacht TEXT,            -- '' = alle, 'Man', 'Vrouw'
    max_leeftijd INTEGER,     -- NULL = geen grens
    student TEXT,             -- '' = alle, 'ja' = alleen studenten, 'nee' = geen studenten
    uiterlijke_ingang TEXT,   -- ISO-datum: opgegeven verhuisdatum uiterlijk deze dag; NULL = geen grens
    actief INTEGER NOT NULL DEFAULT 0,
    actief_sinds TEXT,        -- alleen ter info (sinds wanneer het aan staat)
    PRIMARY KEY (pand_slug, kamer)
);
CREATE TABLE IF NOT EXISTS sync_status (
    sleutel TEXT PRIMARY KEY,
    waarde TEXT
);
"""

# Kamernet zet de vaste velden als "<b>Label:</b> waarde <br/>" onder de vrije tekst.
# Nederlandse labels (we draaien met locale nl-NL), Engelse als vangnet.
_LABELS = {
    "verblijfsduur": "verblijfsduur", "length of stay": "verblijfsduur", "duration of stay": "verblijfsduur",
    "geslacht": "geslacht", "gender": "geslacht",
    "leeftijd": "leeftijd", "age": "leeftijd",
    "beroeps": "beroep", "beroep": "beroep", "occupation": "beroep",
    "gesproken taal": "talen", "spoken language": "talen", "languages spoken": "talen",
    "huisdieren": "huisdieren", "pets": "huisdieren",
    "verwachte verhuisdatum": "verhuisdatum", "expected moving date": "verhuisdatum",
    "mensen verhuizen": "personen", "people moving": "personen",
}


_EXTRA_KOLOMMEN = {
    "reactie": {"verzend_pogingen": "INTEGER NOT NULL DEFAULT 0", "verzend_fout": "TEXT"},
}

MAX_VERZENDPOGINGEN = 3


def verbind(state_dir: str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(Path(state_dir) / DB_NAAM), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    for tabel, kolommen in _EXTRA_KOLOMMEN.items():
        bestaand = {r["name"] for r in conn.execute(f"PRAGMA table_info({tabel})")}
        for kolom, definitie in kolommen.items():
            if kolom not in bestaand:
                conn.execute(f"ALTER TABLE {tabel} ADD COLUMN {kolom} {definitie}")
    return conn


def _schoon(tekst: str) -> str:
    return html.unescape(re.sub(r"\s+", " ", tekst or "")).replace("​", "").strip()


def _maanden(verblijfsduur: str | None) -> int | None:
    """'6 maanden' -> 6, '1 jaar' -> 12, '2+ jaar' -> 24."""
    if not verblijfsduur:
        return None
    m = re.search(r"(\d+)\s*\+?\s*(maand|month|jaar|year)", verblijfsduur.lower())
    if not m:
        return None
    n = int(m.group(1))
    return n * 12 if m.group(2) in ("jaar", "year") else n


def _datum_iso(waarde: str | None) -> str | None:
    """'01/02/2027' (dd/mm/jjjj) -> '2027-02-01'."""
    m = re.search(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", waarde or "")
    if not m:
        return None
    try:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat()
    except ValueError:
        return None


def _getal(waarde: str | None) -> int | None:
    m = re.search(r"\d+", waarde or "")
    return int(m.group()) if m else None


def parse_bericht(bericht_html: str) -> dict:
    """Splitst een Kamernet-reactie in de vrije tekst en de vaste velden."""
    ruw = bericht_html or ""
    velden: dict = {}
    eerste_label = None
    for m in re.finditer(r"<b>\s*([^<:]+?)\s*:\s*</b>(.*?)(?=<br\s*/?>|<b>|$)", ruw, re.S | re.I):
        sleutel = _LABELS.get(_schoon(m.group(1)).lower())
        if sleutel:
            velden[sleutel] = _schoon(m.group(2))
            eerste_label = m.start() if eerste_label is None else eerste_label
    vrij = ruw[:eerste_label] if eerste_label is not None else ruw
    vrij = re.sub(r"<h\d>.*?</h\d>", "", vrij, flags=re.S | re.I)
    vrij = re.sub(r"<br\s*/?>", "\n", vrij, flags=re.I)
    vrij = html.unescape(re.sub(r"<[^>]+>", "", vrij)).replace("​", "").strip()
    return {
        "tekst": vrij,
        "verblijfsduur": velden.get("verblijfsduur"),
        "verblijf_maanden": _maanden(velden.get("verblijfsduur")),
        "geslacht": velden.get("geslacht"),
        "leeftijd": _getal(velden.get("leeftijd")),
        "beroep": velden.get("beroep"),
        "talen": velden.get("talen"),
        "huisdieren": velden.get("huisdieren"),
        "verhuisdatum": _datum_iso(velden.get("verhuisdatum")),
        "personen": _getal(velden.get("personen")),
    }


def _nu() -> str:
    from .utils import nu_amsterdam
    return nu_amsterdam().replace(tzinfo=None).isoformat(timespec="seconds")


def bewaar_advertentie(conn: sqlite3.Connection, ad: dict) -> None:
    """`ad` = een item uit Kamernet's `myListings` (mijn-advertenties)."""
    conn.execute(
        """INSERT INTO advertentie (listing_id, titel, straat, huisnummer, toevoeging, prijs, oppervlakte,
                                    status_id, aantal_reacties, aantal_views, laatst_gezien)
           VALUES (:id, :titel, :straat, :nr, :toev, :prijs, :opp, :status, :reacties, :views, :nu)
           ON CONFLICT(listing_id) DO UPDATE SET
             titel=excluded.titel, straat=excluded.straat, huisnummer=excluded.huisnummer,
             toevoeging=excluded.toevoeging, prijs=excluded.prijs, oppervlakte=excluded.oppervlakte,
             status_id=excluded.status_id, aantal_reacties=excluded.aantal_reacties,
             aantal_views=excluded.aantal_views, laatst_gezien=excluded.laatst_gezien""",
        {
            "id": int(ad["RoomAdvertID"]),
            "titel": _schoon(ad.get("EnglishTitle") or ad.get("DutchTitle") or ""),
            "straat": ad.get("Street"), "nr": ad.get("HouseNumber"), "toev": ad.get("HouseNumberAddition"),
            "prijs": ad.get("PriceRental"), "opp": ad.get("Surface"),
            "status": ad.get("RoomAdvertStatusTypeID"), "reacties": ad.get("NbReactions"),
            "views": ad.get("NbViews"), "nu": _nu(),
        },
    )


def bewaar_reactie(conn: sqlite3.Connection, listing_id: int, gesprek: dict) -> bool:
    """`gesprek` = een item uit Kamernet's `conversations`. Geeft True bij een nieuwe
    reactie. De keuze van de gebruiker blijft bij een update ongemoeid. `message` is
    het laatste bericht van het gesprek: na een antwoord (van ons of van hen) staan
    de profielvelden er niet meer in, dus een leeg veld overschrijft niets."""
    cid = int(gesprek["conversationID"])
    bestond = conn.execute("SELECT 1 FROM reactie WHERE conversation_id = ?", (cid,)).fetchone() is not None
    velden = parse_bericht(gesprek.get("message") or "")
    velden.update({
        "cid": cid, "listing_id": int(listing_id),
        "voornaam": gesprek.get("participantFirstName"), "achternaam": gesprek.get("participantLastName"),
        "datum": gesprek.get("messageSendDate"), "match_score": gesprek.get("matchScoreLevel"),
        "gelezen": 1 if gesprek.get("isRead") else 0, "nu": _nu(),
    })
    conn.execute(
        """INSERT INTO reactie (conversation_id, listing_id, voornaam, achternaam, tekst, datum, verblijfsduur,
                                verblijf_maanden, geslacht, leeftijd, beroep, talen, huisdieren, verhuisdatum,
                                personen, match_score, gelezen, eerst_gezien)
           VALUES (:cid, :listing_id, :voornaam, :achternaam, :tekst, :datum, :verblijfsduur, :verblijf_maanden,
                   :geslacht, :leeftijd, :beroep, :talen, :huisdieren, :verhuisdatum, :personen, :match_score,
                   :gelezen, :nu)
           ON CONFLICT(conversation_id) DO UPDATE SET
             listing_id=excluded.listing_id, voornaam=excluded.voornaam, achternaam=excluded.achternaam,
             tekst=excluded.tekst, datum=excluded.datum, verblijfsduur=COALESCE(excluded.verblijfsduur, reactie.verblijfsduur),
             verblijf_maanden=COALESCE(excluded.verblijf_maanden, reactie.verblijf_maanden), geslacht=COALESCE(excluded.geslacht, reactie.geslacht), leeftijd=COALESCE(excluded.leeftijd, reactie.leeftijd),
             beroep=COALESCE(excluded.beroep, reactie.beroep), talen=COALESCE(excluded.talen, reactie.talen), huisdieren=COALESCE(excluded.huisdieren, reactie.huisdieren),
             verhuisdatum=COALESCE(excluded.verhuisdatum, reactie.verhuisdatum), personen=COALESCE(excluded.personen, reactie.personen), match_score=excluded.match_score,
             gelezen=excluded.gelezen""",
        velden,
    )
    return not bestond


def koppel(conn: sqlite3.Connection, listing_id: int, pand_slug: str | None, kamer: str | None) -> None:
    conn.execute(
        "UPDATE advertentie SET pand_slug = ?, kamer = ? WHERE listing_id = ?",
        (pand_slug or None, kamer or None, int(listing_id)),
    )


def zet_keuze(conn: sqlite3.Connection, conversation_ids: list[int], keuze: str) -> int:
    if keuze not in KEUZES:
        raise ValueError(f"onbekende keuze {keuze!r}")
    nu = _nu()
    n = 0
    for cid in conversation_ids:
        n += conn.execute(
            "UPDATE reactie SET keuze = ?, keuze_op = ? WHERE conversation_id = ?", (keuze, nu, int(cid)),
        ).rowcount
    return n


def lijst_advertenties(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT a.*, (SELECT COUNT(*) FROM reactie r WHERE r.listing_id = a.listing_id) AS n_reacties,
                  (SELECT COUNT(*) FROM reactie r WHERE r.listing_id = a.listing_id AND r.keuze = 'nieuw') AS n_nieuw
           FROM advertentie a ORDER BY a.straat, a.listing_id"""
    ).fetchall()


@dataclass
class Filter:
    listing_id: int | None = None
    keuze: str | None = None          # None = alle
    min_leeftijd: int | None = None
    max_leeftijd: int | None = None
    alleen_studenten: bool = False    # beroep bevat "student"
    verhuis_vanaf: str | None = None  # ISO-datum
    verhuis_tot: str | None = None    # ISO-datum
    min_maanden: int | None = None
    zoek: str | None = None           # in naam/tekst/talen


def lijst_reacties(conn: sqlite3.Connection, f: Filter | None = None) -> list[sqlite3.Row]:
    f = f or Filter()
    waar, args = [], []
    if f.listing_id:
        waar.append("r.listing_id = ?"); args.append(f.listing_id)
    if f.keuze:
        waar.append("r.keuze = ?"); args.append(f.keuze)
    if f.min_leeftijd is not None:
        waar.append("r.leeftijd >= ?"); args.append(f.min_leeftijd)
    if f.max_leeftijd is not None:
        waar.append("r.leeftijd <= ?"); args.append(f.max_leeftijd)
    if f.alleen_studenten:
        waar.append("LOWER(COALESCE(r.beroep, '')) LIKE '%student%'")
    if f.verhuis_vanaf:
        waar.append("r.verhuisdatum >= ?"); args.append(f.verhuis_vanaf)
    if f.verhuis_tot:
        waar.append("r.verhuisdatum <= ?"); args.append(f.verhuis_tot)
    if f.min_maanden is not None:
        waar.append("r.verblijf_maanden >= ?"); args.append(f.min_maanden)
    if f.zoek:
        waar.append("(LOWER(COALESCE(r.voornaam,'') || ' ' || COALESCE(r.achternaam,'') || ' ' || "
                    "COALESCE(r.tekst,'') || ' ' || COALESCE(r.talen,'')) LIKE ?)")
        args.append(f"%{f.zoek.lower()}%")
    sql = ("SELECT r.*, a.straat, a.huisnummer, a.prijs, a.pand_slug, a.kamer FROM reactie r "
           "LEFT JOIN advertentie a ON a.listing_id = r.listing_id")
    if waar:
        sql += " WHERE " + " AND ".join(waar)
    sql += " ORDER BY r.datum DESC"
    return conn.execute(sql, args).fetchall()


def zet_status(conn: sqlite3.Connection, sleutel: str, waarde: str) -> None:
    conn.execute(
        "INSERT INTO sync_status (sleutel, waarde) VALUES (?, ?) "
        "ON CONFLICT(sleutel) DO UPDATE SET waarde = excluded.waarde",
        (sleutel, waarde),
    )


def lees_status(conn: sqlite3.Connection) -> dict:
    return {r["sleutel"]: r["waarde"] for r in conn.execute("SELECT sleutel, waarde FROM sync_status")}


# --- Automatische eerste reactie per Steenhub-kamer ---------------------------

_GESLACHT = {"man": "Man", "male": "Man", "vrouw": "Vrouw", "female": "Vrouw"}


def laad_auto_reactie(conn: sqlite3.Connection, pand_slug: str, kamer: str) -> dict | None:
    rij = conn.execute(
        "SELECT * FROM auto_reactie WHERE pand_slug = ? AND kamer = ?", (pand_slug, kamer),
    ).fetchone()
    return dict(rij) if rij else None


def bewaar_auto_reactie(
    conn: sqlite3.Connection, pand_slug: str, kamer: str, *, tekst: str, geslacht: str = "",
    max_leeftijd: int | None = None, student: str = "", uiterlijke_ingang: str | None = None,
) -> None:
    """Tekst + filters opslaan; aan/uit blijft zoals het was."""
    conn.execute(
        """INSERT INTO auto_reactie (pand_slug, kamer, tekst, geslacht, max_leeftijd, student, uiterlijke_ingang)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(pand_slug, kamer) DO UPDATE SET tekst=excluded.tekst, geslacht=excluded.geslacht,
             max_leeftijd=excluded.max_leeftijd, student=excluded.student,
             uiterlijke_ingang=excluded.uiterlijke_ingang""",
        (pand_slug, kamer, (tekst or "").strip(), geslacht if geslacht in ("Man", "Vrouw") else "",
         max_leeftijd, student if student in ("ja", "nee") else "", uiterlijke_ingang or None),
    )


def zet_auto_actief(conn: sqlite3.Connection, pand_slug: str, kamer: str, aan: bool) -> None:
    """Aan = alle (bestaande en nieuwe) reacties die voldoen krijgen het bericht; uit = niets meer."""
    conn.execute(
        "INSERT INTO auto_reactie (pand_slug, kamer) VALUES (?, ?) ON CONFLICT(pand_slug, kamer) DO NOTHING",
        (pand_slug, kamer),
    )
    conn.execute(
        "UPDATE auto_reactie SET actief = ?, actief_sinds = ? WHERE pand_slug = ? AND kamer = ?",
        (1 if aan else 0, _nu() if aan else None, pand_slug, kamer),
    )


def voldoet(reactie, cfg: dict) -> bool:
    """Voldoet een reactie aan de filters? Alleen wie aantoonbaar niet past valt af:
    een ontbrekend gegeven (niet ingevuld in het Kamernet-profiel) telt als 'kan
    passen', zodat elke potentiele kanshebber het bericht krijgt (wens gebruiker;
    wie toch niet past valt later in Steenhub zelf af)."""
    r = dict(reactie)
    geslacht = (r.get("geslacht") or "").strip().lower()
    if cfg.get("geslacht") and geslacht:
        if _GESLACHT.get(geslacht) != cfg["geslacht"]:
            return False
    if cfg.get("max_leeftijd") is not None and r.get("leeftijd") is not None:
        if r["leeftijd"] > cfg["max_leeftijd"]:
            return False
    beroep = (r.get("beroep") or "").strip().lower()
    if cfg.get("student") and beroep:
        if ("student" in beroep) != (cfg["student"] == "ja"):
            return False
    if cfg.get("uiterlijke_ingang") and r.get("verhuisdatum"):
        if r["verhuisdatum"] > cfg["uiterlijke_ingang"]:
            return False
    return True


def persoonlijk(tekst: str, reactie) -> str:
    """{voornaam} in de tekst wordt de voornaam van de reageerder."""
    return (tekst or "").replace("{voornaam}", (dict(reactie).get("voornaam") or "").strip() or "there")


def te_versturen(conn: sqlite3.Connection) -> list[tuple[sqlite3.Row, str]]:
    """(reactie, berichttekst) voor elke reactie die nu de automatische eerste
    reactie moet krijgen: advertentie gekoppeld aan een kamer met een actieve
    instelling + tekst, nog niets verstuurd, niet afgewezen, en voldoet aan de
    filters. Ook reacties van vóór het aanzetten (wens gebruiker): wie al een bericht
    van ons heeft (handmatig), wordt bij het versturen herkend en overgeslagen."""
    uit = []
    rijen = conn.execute(
        """SELECT r.*, c.tekst AS auto_tekst, c.geslacht AS f_geslacht, c.max_leeftijd AS f_max_leeftijd,
                  c.student AS f_student, c.uiterlijke_ingang AS f_uiterlijke_ingang
           FROM reactie r
           JOIN advertentie a ON a.listing_id = r.listing_id
           JOIN auto_reactie c ON c.pand_slug = a.pand_slug AND c.kamer = a.kamer
           WHERE c.actief = 1 AND COALESCE(c.tekst, '') != '' AND c.actief_sinds IS NOT NULL
             AND r.bericht_verzonden_op IS NULL
             AND r.keuze != 'afgewezen' AND r.verzend_pogingen < ?
           ORDER BY r.datum""",
        (MAX_VERZENDPOGINGEN,),
    ).fetchall()
    for r in rijen:
        cfg = {"geslacht": r["f_geslacht"], "max_leeftijd": r["f_max_leeftijd"],
               "student": r["f_student"], "uiterlijke_ingang": r["f_uiterlijke_ingang"]}
        if voldoet(r, cfg):
            uit.append((r, persoonlijk(r["auto_tekst"], r)))
    return uit


def markeer_verzonden(conn: sqlite3.Connection, conversation_id: int) -> None:
    nu = _nu()
    conn.execute(
        """UPDATE reactie SET bericht_verzonden_op = ?, verzend_fout = NULL,
             keuze = CASE WHEN keuze = 'nieuw' THEN 'uitnodigen' ELSE keuze END,
             keuze_op = CASE WHEN keuze = 'nieuw' THEN ? ELSE keuze_op END
           WHERE conversation_id = ?""",
        (nu, nu, int(conversation_id)),
    )


def markeer_fout(conn: sqlite3.Connection, conversation_id: int, fout: str) -> None:
    conn.execute(
        "UPDATE reactie SET verzend_pogingen = verzend_pogingen + 1, verzend_fout = ? WHERE conversation_id = ?",
        (fout[:300], int(conversation_id)),
    )


def _normaliseer_tekst(t: str) -> str:
    return " ".join((t or "").split()).lower()


def eigen_berichten(details: dict, eigen_ids: set, tekst: str = "") -> tuple[list[str], int | None]:
    """Berichten van ons in een gesprek (conversationDetailsResponse). Kamernet gebruikt
    voor de afzender van berichten een ánder ID dan de UserID van de advertentie, dus we
    herkennen een eigen bericht aan een bekend afzender-ID óf aan onze eigen tekst (het
    begin ervan). Geeft ook het afzender-ID terug van een bericht dat aan de tekst
    herkend werd, zodat dat ID onthouden kan worden."""
    begin = _normaliseer_tekst(tekst)[:80]
    ander = details.get("otherParticipantUserID")
    gevonden, afzender = [], None
    for m in details.get("conversationMessages") or []:
        van = m.get("senderUserID")
        if van is not None and van == ander:
            continue
        if van in eigen_ids:
            gevonden.append(m.get("text") or "")
        elif begin and _normaliseer_tekst(m.get("text") or "").startswith(begin):
            gevonden.append(m.get("text") or "")
            afzender = van
    return gevonden, afzender
