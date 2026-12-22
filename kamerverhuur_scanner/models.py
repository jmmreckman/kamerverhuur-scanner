"""Datamodellen die door de sheet-, bunq- en matching-modules gedeeld worden."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import Enum

from .utils import is_bunq_iban


class Status(str, Enum):
    BETAALD = "Betaald"
    TE_WEINIG = "Te weinig ontvangen"
    TE_VEEL = "Te veel ontvangen"
    NIET_ONTVANGEN = "Nog niet ontvangen"


@dataclass(frozen=True)
class Tenant:
    row_index: int  # rijnummer in de Google Sheet (voor terugschrijven)
    naam: str  # leeg = kamer staat leeg (geen huurder)
    kamer: str
    verwacht_bedrag: Decimal  # totale huur (kale huur + servicekosten) - dit moet binnenkomen
    iban: str | None = None
    zoekwoord: str | None = None
    kale_huurprijs: Decimal | None = None
    servicekosten: Decimal | None = None
    contract_einddatum: str | None = None  # vrije tekst: kan een datum zijn of "onbepaalde tijd"
    opmerking: str | None = None
    beschikbaar: bool = False  # staat deze kamer op de publieke aanbodpagina?
    advertentie_omschrijving: str | None = None
    advertentie_map_id: str | None = None  # Drive-map met foto's/video's voor de aanbodpagina
    email: str | None = None
    telefoonnummer: str | None = None
    # Onderstaande velden zijn puur voor het invullen van het huurcontract
    # (zie contract_templates/huurovereenkomst_voorbeeld.html) - vrije tekst,
    # want dit zijn geen bedragen/datums die de site zelf hoeft te berekenen.
    geboortedatum: str | None = None
    geboorteplaats: str | None = None  # bv. "Tatabánya, Hungary"
    studentnummer: str | None = None
    studierichting: str | None = None
    borgsteller_naam: str | None = None
    borgsteller_relatie: str | None = None  # bv. "Father"
    contract_startdatum: str | None = None
    # Waarborgsom die bij de instapmaand betaald is (naast de eerste
    # huur/pro-rata huur) - gebruikt door backfill_geschiedenis()/run_check()
    # om te voorkomen dat de instapmaand als "te veel ontvangen" verschijnt.
    borg_bedrag: Decimal | None = None
    # Onderstaande velden zijn puur voor de publieke aanbodpagina/advertentie
    # (zie webapp/ads.py en de "Aanbod beheren"-pagina) - bewust losgekoppeld
    # van de "echte" operationele velden hierboven (verwacht_bedrag/
    # borg_bedrag), want een geadverteerde kamer heeft vaak nog geen huurder
    # (en dus geen ingevulde borg) en de geadverteerde prijs mag afwijken van
    # de huur van de HUIDIGE/vorige huurder.
    advertentie_prijs: Decimal | None = None
    advertentie_oppervlakte: str | None = None  # vrije tekst, bv. "18 m²"
    advertentie_beschikbaar_per: str | None = None  # vrije tekst/datum
    advertentie_beschikbaar_tot: str | None = None  # vrije tekst/datum, leeg = onbepaalde tijd
    advertentie_borg: Decimal | None = None
    # Tonen op de publieke aanbodpagina, maar duidelijk als VERHUURD gemarkeerd (rood).
    # Zo oogt het aanbod voller/professioneler terwijl bezoekers zien dat de kamer weg is;
    # je kunt 'm wel openen/bekijken, maar niet erop reageren. Los van `beschikbaar`;
    # als dit aan staat wint "verhuurd" (ook als beschikbaar ook aan zou staan).
    aanbod_verhuurd: bool = False
    # "Under option" (oranje) op de aanbodpagina: er is een kandidaat in optie, de
    # kamer staat nog wel online en er kan (als reserve) nog op gereageerd worden.
    # Alleen relevant als de kamer beschikbaar is; "verhuurd" wint.
    aanbod_optie: bool = False
    # Of de huurder van deze kamer verplicht student moet zijn. True (standaard,
    # zodat bestaande kamers hun huidige gedrag houden) = het aanmeldformulier
    # vraagt direct de studiegegevens + bewijs van inschrijving. False = het
    # formulier vraagt eerst "are you a student?"; kiest de aanmelder "No", dan
    # vervallen de studievragen (studie, studentnummer) én het inschrijvingsbewijs.
    studenten_verplicht: bool = True
    # Huur van de KAMER (voor de volgende huurder): de invulbasis in "Kamers
    # bewerken". Totale huur en borg volgen daaruit (zie vraag_*). Leeg = val
    # terug op de huidige advertentieprijs / de huur van de huidige huurder.
    kamer_kale_huurprijs: Decimal | None = None
    kamer_servicekosten: Decimal | None = None

    @property
    def huur_vanaf(self) -> str | None:
        """Begin huur: één veld (contract_startdatum), zelfde in Kamers en Huurders.
        Oude advertentiedatum alleen nog als terugval."""
        return self.contract_startdatum or self.advertentie_beschikbaar_per

    @property
    def huur_tot(self) -> str | None:
        return self.contract_einddatum or self.advertentie_beschikbaar_tot

    @property
    def huur_tot_datum(self) -> str | None:
        """Einde huur als datum (geen "onbepaalde tijd" e.d.), voor het aanbod."""
        tot = self.huur_tot
        return tot if tot and any(c.isdigit() for c in tot) else None

    @property
    def vraag_servicekosten(self) -> Decimal | None:
        return self.kamer_servicekosten if self.kamer_servicekosten is not None else self.servicekosten

    @property
    def vraag_kale_huurprijs(self) -> Decimal | None:
        if self.kamer_kale_huurprijs is not None:
            return self.kamer_kale_huurprijs
        service = self.vraag_servicekosten
        if self.advertentie_prijs is not None and service is not None and self.advertentie_prijs > service:
            return self.advertentie_prijs - service
        return self.kale_huurprijs

    @property
    def vraag_totaal(self) -> Decimal | None:
        kale, service = self.vraag_kale_huurprijs, self.vraag_servicekosten
        if kale is not None:
            return kale + (service or Decimal("0"))
        return self.advertentie_prijs if self.advertentie_prijs is not None else self.verwacht_bedrag

    @property
    def vraag_borg(self) -> Decimal | None:
        """Waarborgsom = tweemaal de kale huur."""
        kale = self.vraag_kale_huurprijs
        return kale * 2 if kale is not None else self.advertentie_borg


@dataclass(frozen=True)
class Payment:
    bedrag: Decimal
    valuta: str
    tegenpartij_naam: str
    tegenpartij_iban: str | None
    omschrijving: str
    datum: date


@dataclass
class TenantResult:
    tenant: Tenant
    ontvangen_bedrag: Decimal
    status: Status
    gematchte_betalingen: list[Payment] = field(default_factory=list)


@dataclass(frozen=True)
class HistorieRegel:
    """Eén regel betaalgeschiedenis - precies 1 per kamer per kalendermaand
    ("maand", formaat "jjjj-mm"). Wordt bij elke controle bijgewerkt in
    plaats van een nieuwe regel toe te voegen, zodat vaker controleren in
    dezelfde maand de betrouwbaarheidsscore niet vertekent."""
    maand: str
    kamer: str
    huurder: str
    verwacht_bedrag: Decimal
    ontvangen_bedrag: Decimal
    status: Status
    betaaldatum: date | None = None  # datum van de (laatste) betaling, None = nog niet ontvangen


@dataclass(frozen=True)
class Verhuurder:
    """Eén verhuurder/eigenaar zoals genoemd in het huurcontract."""
    naam: str
    adres: str = ""
    # Mailadres voor het ondertekenverzoek. Leeg = oude koppeling op volgorde
    # met EMAIL_BCC + extra_bcc van het pand (zie ondertekenen.start_ondertekenronde).
    email: str = ""


@dataclass(frozen=True)
class VertrokkenHuurder:
    """Momentopname van een huurder die een kamer heeft verlaten (bv. omdat er
    een nieuwe huurder voor die kamer is ingevoerd) - blijft nog een tijdje
    prominent (grijs/gearchiveerd) zichtbaar op de Huurders-pagina, en
    daarna nog altijd permanent terug te vinden via de "Oude huurders"-
    pagina, zodat je nog bij hun contactgegevens en betaalgeschiedenis kunt
    als er nog iets afgehandeld moet worden."""
    kamer: str
    naam: str
    email: str | None
    telefoonnummer: str | None
    contract_einddatum: str | None
    vertrokken_op: date  # moment waarop deze huurder als 'vertrokken' is gearchiveerd
    # rijnummer in de "Vertrokken"-sheet (voor de "Oude huurders"-detailpagina)
    row_index: int = 0
    # Betaalgegevens van vóór het vertrek: nodig om in de wisselmaand de laatste
    # (pro-rata) huur van de vertrekkende huurder nog aan de kamer te koppelen
    # (zie runner.run_check). Leeg bij oudere archiveringen.
    iban: str | None = None
    zoekwoord: str | None = None
    verwacht_bedrag: Decimal | None = None


@dataclass(frozen=True)
class Pand:
    slug: str  # korte code in URL's, bv. "mahoniestraat"
    naam: str  # weergavenaam, bv. "Mahoniestraat 15"
    google_sheet_id: str
    google_sheet_worksheet: str
    history_worksheet: str
    bunq_rekening_iban: str
    aanmeldingen_worksheet: str = "Aanmeldingen"
    bezichtigingen_worksheet: str = "Bezichtigingen"
    vertrokken_worksheet: str = "Vertrokken"
    # Extra BCC-adressen die alleen voor dít pand meegaan bij herinnering/
    # ingebrekestelling-mails (bv. een mede-eigenaar van alleen dit pand) -
    # naast de adressen in EMAIL_BCC (.env), die voor alle panden gelden.
    extra_bcc: list[str] = field(default_factory=list)
    # Onderstaande velden zijn puur voor het invullen van het huurcontract
    # (zie contract_templates/huurovereenkomst_voorbeeld.html).
    postcode: str = ""
    plaats: str = ""
    verhuurders: list[Verhuurder] = field(default_factory=list)
    rekeninghouder_naam: str = ""  # naam op de bankrekening waarop de huur binnenkomt
    gedeelde_ruimtes: str = ""  # bv. "keuken, badkamer, woonkamer, tuin"
    bijzondere_bepalingen: str = ""  # huisregels/extra bepalingen, vrije tekst
    gemeente_meldpunt: str = ""  # meldpunt ongewenst verhuurgedrag van de gemeente
    # Bepaalt of de contract-/ondertekenmails de Bold digitale sleutel noemen
    # (zie webapp/contracts.py: bouw_concept_email() en
    # webapp/ondertekenen.py: bouw_betaal_en_tekenmail()) - niet elk pand
    # heeft een Bold slim slot.
    heeft_bold_slot: bool = True
    # Vaste maandelijkse onderhoudsreserve die als kostenpost meetelt in de
    # winstberekening (zie kamerverhuur_scanner/winst.py) - bewust een vrij
    # in te vullen bedrag per pand (geen automatische aanname/percentage),
    # zelf in te stellen bij "Panden beheren".
    onderhoud_reserve_per_maand: Decimal | None = None
    # Handmatig ingevulde vaste energiekosten per maand (kostenpost in de
    # winstberekening). Leeg = €0. Bewust handmatig i.p.v. uit de automatisch
    # herkende vaste lasten - vul 'm alleen in als je energie zelf wilt
    # opgeven (en negeer dan eventueel de automatisch herkende energie-last op
    # de winstpagina om dubbeltellen te voorkomen).
    energiekosten_per_maand: Decimal | None = None
    # Handmatige override van de vaste belastingpost per maand. Leeg = de
    # standaard van winst.BELASTING_PER_MAAND (€75).
    belasting_per_maand: Decimal | None = None
    # Hypotheekgegevens per maand, voor het Huuroverzicht ("bankview", zie
    # kamerverhuur_scanner/huuroverzicht.py). Bewust financiële data -> leeft in
    # properties.json op de VPS, NOOIT in git. `hypotheek_rente_per_maand` voedt
    # de netto (kale huur - rente) en de ICR (kale huur / rente);
    # `hypotheek_last_per_maand` (rente + aflossing) staat er puur ter info bij.
    # Beide leeg = onbekend (pand telt dan niet mee in netto/ICR).
    hypotheek_rente_per_maand: Decimal | None = None
    hypotheek_last_per_maand: Decimal | None = None
    # Openstaande hypotheekschuld (restschuld) van dit pand, voor het schulden-
    # overzicht op het Huuroverzicht (totale schuld per pand + portefeuille). Puur
    # informatief (telt niet mee in netto/ICR). Leeg = onbekend. Financiële data ->
    # leeft in de DB op de VPS, NOOIT in git.
    hypotheek_schuld: Decimal | None = None
    # Aantal eigenaren/beheerders dat de winst van dit pand deelt, voor "jouw
    # aandeel" op het Huuroverzicht. Leeg = val terug op het aantal accounts met
    # toegang tot dit pand (webapp/app.py: _aantal_beheerders()).
    aantal_eigenaren: int | None = None
    # Vrije lijst met sleutelomschrijvingen van dit pand (bv. "Lips 961 Second
    # floor street side") - puur informatief, getoond op de Sleuteloverzicht-pagina.
    sleutels: list[str] = field(default_factory=list)
    # Herkenningskleur van dit pand (hex, bv. "#1b7a43"). Leeg = geen eigen kleur.
    # Wordt alleen zichtbaar voor gebruikers die "kleurenherkenning panden" aan
    # hebben staan: dan kleurt de site-accent (navigatie, knoppen, pandkiezer)
    # mee in deze kleur op de pagina's van dit pand. Zie webapp/templates/base.html.
    kleur: str = ""
    # Korte code in hoofdletters voor overzichten (bv. "BAU", "MENK"), o.a. als
    # pand-merkje bij "Wat vraagt aandacht". Leeg = afgeleid van de pandnaam.
    afkorting: str = ""

    @property
    def heeft_bunq_rekening(self) -> bool:
        """True als de rekening van dit pand een bunq-IBAN is en de betalingen dus
        automatisch uitgelezen kunnen worden. Bij een IBAN van een andere bank (bv. een
        gezamenlijke Rabo-rekening) slaat de app de automatische betaalcontrole/
        lastenscan over i.p.v. een fout te geven - zie is_bunq_iban()."""
        return is_bunq_iban(self.bunq_rekening_iban)


@dataclass(frozen=True)
class Aanmelding:
    """Eén reactie op een kameraanbod, via het publieke aanmeldformulier."""
    naam: str
    email: str
    telefoon: str
    huidig_adres: str
    studie: str
    studentnummer: str
    gewenste_ingangsdatum: str
    gewenste_huurduur: str
    inkomstenbron: str
    inkomsten_bedrag: str
    borgsteller: str
    bezichtiging: str
    videobel_nummer: str
    bewijs_inschrijving_link: str
    borgsteller_naam: str = ""
    borgsteller_relatie: str = ""
    borgsteller_email: str = ""
