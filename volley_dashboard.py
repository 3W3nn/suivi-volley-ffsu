#!/usr/bin/env python3
"""Tableau de bord volley FFSU.

Recupere les classements et les matchs publies sur gestion.mysportu.com
(pages publiques « synthese ») et genere une page HTML autonome :
tableau_volley.html.

Utilisation :
    python volley_dashboard.py              # telecharge, genere, ouvre la page
    python volley_dashboard.py --no-open    # sans ouvrir le navigateur
    python volley_dashboard.py --cache      # regenere la page sans reseau

Aucune dependance : Python 3.9+ suffit.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import html
import http.cookiejar
import json
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

# --------------------------------------------------------------------------
# REGLAGES - c'est la seule partie a modifier
# --------------------------------------------------------------------------
CONFIG = {
    # 2027 = saison 2026-2027
    "saison": 2027,
    "discipline": "D_VOLLEY_6X6",
    # M = masculin, F = feminin, FM = mixte
    "sexe": "M",
    # Niveaux a balayer : FED = France, ZON_INTER = Interligue, ZON = Ligue,
    # LIG = Academique, CLU = Local
    "niveaux": ["ZON_INTER"],
    # Ton equipe, ta competition et ta phase (les numeros sont dans l'adresse
    # de la page MySportU : competition_id=..., phase_id=...)
    "mon_equipe_id": 5391,
    "ma_competition_id": 1852,
    "ma_phase_id": 3683,
    # Noms courts personnalises : {numero d'equipe: "nom affiche"}
    "alias": {5391: "INSA HDF"},
}
# --------------------------------------------------------------------------

BASE = "https://gestion.mysportu.com"
DOSSIER = Path(__file__).resolve().parent
MODELE = DOSSIER / "modele_tableau.html"
SORTIE = DOSSIER / "tableau_volley.html"
CACHE = DOSSIER / "donnees_volley.json"
PAUSE = 0.25  # secondes entre deux requetes, pour menager le site
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)
SEXES = {"M": "Masculin", "F": "Féminin", "FM": "Mixte"}
NIVEAUX = {
    "FED": "France",
    "ZON_INTER": "Interligue",
    "ZON": "Ligue",
    "LIG": "Académique",
    "CLU": "Local",
}


class ErreurSite(Exception):
    """Le site n'a pas repondu comme prevu."""


def dire(message: str) -> None:
    print(message, flush=True)


# --------------------------------------------------------------------------
# Acces au site
# --------------------------------------------------------------------------
class ResteSurLeSite(urllib.request.HTTPRedirectHandler):
    """Refuse toute redirection vers un autre site : le jeton de session ne
    doit jamais partir ailleurs que sur MySportU."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith(BASE + "/"):
            raise urllib.error.HTTPError(newurl, code, "redirection hors du site refusée", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class MySportU:
    """Session sur les pages publiques « synthese » de MySportU."""

    def __init__(self) -> None:
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar), ResteSurLeSite()
        )
        self.jeton = ""
        self.page = ""
        self.props: dict = {}
        self.nb_requetes = 0

    def _ouvrir(self, requete: urllib.request.Request) -> bytes:
        derniere: Exception | None = None
        for essai in range(3):
            try:
                self.nb_requetes += 1
                with self.opener.open(requete, timeout=40) as reponse:
                    return reponse.read()
            except urllib.error.HTTPError as erreur:
                # 429 = trop de requetes, 5xx = panne passagere : on reessaie
                if erreur.code != 429 and erreur.code < 500:
                    raise
                derniere = erreur
                time.sleep(4)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as erreur:
                derniere = erreur
            time.sleep(1.5 * (essai + 1))
        raise ErreurSite(f"le site ne répond pas ({derniere})")

    def ouvrir_session(self) -> None:
        """Charge une page publique pour obtenir les cookies et le jeton CSRF."""
        self.page = (
            f"{BASE}/sportif/synthese/classements?saison={CONFIG['saison']}"
            f"&discipline={CONFIG['discipline']}&sexe={CONFIG['sexe']}"
        )
        requete = urllib.request.Request(
            self.page, headers={"User-Agent": UA, "Accept-Language": "fr-FR,fr;q=0.9"}
        )
        try:
            texte = self._ouvrir(requete).decode("utf-8", "replace")
        except urllib.error.HTTPError as erreur:
            raise ErreurSite(f"page inaccessible (HTTP {erreur.code})") from erreur
        balise = re.search(r'<meta[^>]*name="csrf-token"[^>]*>', texte)
        trouve = re.search(r'content="([^"]+)"', balise.group(0)) if balise else None
        if not trouve:
            raise ErreurSite("jeton de session introuvable : la page a changé")
        self.jeton = trouve.group(1)
        self.props = {}
        for cle in ("disciplines", "saisons"):
            prop = re.search(rf'\s:{cle}="([^"]*)"', texte)
            if prop:
                try:
                    self.props[cle] = json.loads(html.unescape(prop.group(1)))
                except json.JSONDecodeError:
                    pass

    def post(self, url: str, donnees: dict | None = None, _rejoue: bool = True) -> dict:
        """Appelle une des routes de donnees de la page (meme appel que le site)."""
        if url.startswith("/"):
            url = BASE + url
        if not url.startswith(BASE + "/"):
            # ex. un lien « page suivante » qui pointerait ailleurs
            raise ErreurSite("adresse hors de MySportU refusée")
        corps = json.dumps(donnees or {}).encode("utf-8")
        requete = urllib.request.Request(
            url,
            data=corps,
            method="POST",
            headers={
                "User-Agent": UA,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "fr-FR,fr;q=0.9",
                "Content-Type": "application/json;charset=UTF-8",
                "X-CSRF-TOKEN": self.jeton,
                "X-Requested-With": "XMLHttpRequest",
                "Origin": BASE,
                "Referer": self.page,
            },
        )
        time.sleep(PAUSE)
        try:
            brut = self._ouvrir(requete)
        except urllib.error.HTTPError as erreur:
            if erreur.code == 419 and _rejoue:  # session expiree : on recommence
                self.ouvrir_session()
                return self.post(url, donnees, _rejoue=False)
            raise ErreurSite(f"refus du site (HTTP {erreur.code}) sur {url}") from erreur
        try:
            return json.loads(brut.decode("utf-8"))
        except json.JSONDecodeError as erreur:
            raise ErreurSite(f"réponse illisible sur {url}") from erreur

    def secrets(self) -> list[str]:
        """Valeurs de session qui ne doivent jamais se retrouver dans la page."""
        valeurs = [self.jeton] + [c.value for c in self.jar if c.value]
        valeurs += [urllib.parse.unquote(v) for v in valeurs]
        return sorted({v for v in valeurs if v and len(v) >= 12})


# --------------------------------------------------------------------------
# Mise en forme des noms
# --------------------------------------------------------------------------
MOTS_VIDES = {
    "UNIV", "UNIVERSITE", "UNIVERSITÉ", "DE", "DU", "DES", "LA", "LE", "LES",
    "ECOLE", "ÉCOLE", "ET", "D", "L", "AS", "A.S.", "ASSOCIATION", "SPORTIVE",
}


def sans_accents(texte: str) -> str:
    decompose = unicodedata.normalize("NFD", texte)
    return "".join(c for c in decompose if unicodedata.category(c) != "Mn")


def decouper_nom(nom: str, discipline: str) -> dict:
    """« ÉCOLE X Volley 6X6 Masculin 1 LABEL » -> ecole, numero, label."""
    nom = re.sub(r"\s+", " ", nom or "").strip()
    motif = (
        r"^(?P<ecole>.*?)\s+" + re.escape(discipline)
        + r"\s+(?:Masculin|Féminin|Feminin|Mixte)\s+(?P<num>\d+)\s*(?P<label>.*)$"
    )
    trouve = re.match(motif, nom, flags=re.IGNORECASE)
    if not trouve:
        return {"ecole": nom, "num": 1, "label": ""}
    ecole = trouve.group("ecole").strip()
    ecole = re.sub(r"^\d{4,}\s*-\s*", "", ecole)  # « 059062002 - UNIV ... »
    ecole = re.sub(r"^(ÉCOLE|ECOLE)\s+", "", ecole, flags=re.IGNORECASE)
    return {
        "ecole": ecole or nom,
        "num": int(trouve.group("num")),
        "label": trouve.group("label").strip(" -"),
    }


def abreger(nom: str) -> str:
    """Code court (5 lettres max) pour les en-tetes de grille."""
    mots = [m for m in re.split(r"[\s\-'’/.]+", nom.upper()) if m]
    utiles = [m for m in mots if m not in MOTS_VIDES] or mots or ["?"]
    return sans_accents(utiles[0])[:5]


def type_competition(libelle: str) -> str:
    texte = sans_accents(libelle).lower()
    if "iut" in texte:
        return "IUT"
    if "ecole" in texte:
        return "Écoles"
    if "universit" in texte:
        return "Universités"
    return "Autres"


ZONES = [
    (r"nord[\s-]*est|\bil\s*ne\b", "Nord-Est"),
    (r"sud[\s-]*ouest|\bil\s*so\b", "Sud-Ouest"),
    (r"centre[\s-]*ouest|\bil\s*co\b", "Centre-Ouest"),
    (r"sud[\s-]*est|\bil\s*se\b", "Sud-Est"),
    (r"nord[\s-]*ouest|\bil\s*no\b", "Nord-Ouest"),
    (r"ile[\s-]*de[\s-]*france|\bidf\b", "Île-de-France"),
    (r"bretagne", "Bretagne"),
]


def zone_competition(libelle: str, structure: str) -> str:
    texte = sans_accents(libelle).lower()
    for motif, nom in ZONES:
        if re.search(motif, texte):
            return nom
    return re.sub(r"^LRSU\s+", "", structure or "").strip() or "France"


# --------------------------------------------------------------------------
# Collecte
# --------------------------------------------------------------------------
def date_iso(texte: str | None) -> str | None:
    """« 05/11/2026 14:00 » -> « 2026-11-05T14:00 »."""
    if not texte:
        return None
    for forme in ("%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y"):
        try:
            return dt.datetime.strptime(texte.strip(), forme).strftime("%Y-%m-%dT%H:%M")
        except ValueError:
            continue
    return None


def collecter() -> dict:
    site = MySportU()
    dire("Connexion à MySportU…")
    site.ouvrir_session()

    discipline = next(
        (d["libelle"] for d in site.props.get("disciplines", []) if d.get("code") == CONFIG["discipline"]),
        "Volley 6X6",
    )
    saison = next(
        (s for s in site.props.get("saisons", []) if s.get("saison") == CONFIG["saison"]),
        None,
    )
    saison_libelle = (
        saison["libelle"].replace(" ", "") if saison
        else f"{CONFIG['saison'] - 1}-{CONFIG['saison']}"
    )
    periode = {
        "start_date": f"01/08/{CONFIG['saison'] - 1}",
        "end_date": f"31/08/{CONFIG['saison']}",
    }

    # 1. Catalogue des competitions et de leurs phases
    dire("Lecture du catalogue des compétitions…")
    catalogue = site.post(
        "/sportif/synthese/ajax/filtre-data",
        {
            "saison": CONFIG["saison"],
            "discipline_code": CONFIG["discipline"],
            "sexes": [CONFIG["sexe"]],
            "niveaux": CONFIG["niveaux"],
            "structure_id": None,
            "equipe_id": None,
            "competition_id": None,
            "fields": ["structures", "competitions"],
        },
    )
    brutes = catalogue.get("competitions") or []
    if not brutes:
        raise ErreurSite("aucune compétition trouvée avec ces réglages")

    equipes: dict[int, dict] = {}

    def noter_equipe(ident, nom, logo=None, club=None):
        if ident is None:
            return
        fiche = equipes.get(ident)
        if fiche is None:
            morceaux = decouper_nom(nom or "", discipline)
            alias = CONFIG["alias"].get(ident) or CONFIG["alias"].get(str(ident))
            court = alias or morceaux["ecole"]
            fiche = equipes[ident] = {
                "id": ident,
                "nom": court,
                "num": morceaux["num"],
                "label": morceaux["label"],
                "complet": re.sub(r"\s+", " ", nom or "").strip(),
                "code": abreger(court),
                "club": None,
                "logo": None,
            }
        if logo and not fiche["logo"]:
            fiche["logo"] = logo
        if club and not fiche["club"]:
            fiche["club"] = club

    # 2. Classement de chaque phase
    competitions = []
    for comp in sorted(brutes, key=lambda c: c.get("libelle") or ""):
        structure = (comp.get("structure") or {}).get("nom") or ""
        fiche_comp = {
            "id": comp["id"],
            "libelle": comp.get("libelle") or "",
            "zone": zone_competition(comp.get("libelle") or "", structure),
            "type": type_competition(comp.get("libelle") or ""),
            "niveau": NIVEAUX.get(comp.get("niveau"), comp.get("niveau")),
            "niveau_code": comp.get("niveau"),
            "organisateur": structure,
            "phases": [],
        }
        vues = set()
        for phase in sorted(comp.get("phases") or [], key=lambda p: p.get("ordre") or 0):
            if phase["id"] in vues:
                continue
            vues.add(phase["id"])
            fiche_phase = {
                "id": phase["id"],
                "libelle": (phase.get("libelle") or "").strip(),
                "type": phase.get("type_phase"),  # C championnat, P poules, T tableau final
                "ordre": phase.get("ordre"),
                "tours": [
                    {"tour": t.get("tour"), "libelle": t.get("libelle")}
                    for t in (phase.get("tours") or [])
                ],
                "poules": [
                    {"id": p.get("id"), "libelle": p.get("libelle")}
                    for p in (phase.get("poules") or [])
                ],
                "classements": [],
            }
            if phase.get("type_phase") != "T":
                dire(f"  classement : {fiche_comp['zone']} {fiche_comp['type']} / {fiche_phase['libelle']}")
                try:
                    reponse = site.post(f"/sportif/synthese/ajax/classements/{phase['id']}")
                except ErreurSite as erreur:
                    dire(f"    ! ignoré ({erreur})")
                    reponse = {"data": []}
                groupes = reponse.get("data") or []
                for rang, groupe in enumerate(groupes):
                    lignes = []
                    for ligne in groupe.get("data") or []:
                        equipe = ligne.get("equipe") or {}
                        ident = equipe.get("id")
                        if ident is None:
                            continue
                        proprio = equipe.get("proprietaire") or {}
                        noter_equipe(ident, equipe.get("nom"), ligne.get("logo") or equipe.get("logo"), proprio.get("nom"))
                        lignes.append(
                            {
                                "e": ident,
                                "rang": ligne.get("position"),
                                "pts": ligne.get("nombre_point") or 0,
                                "j": ligne.get("nombre_joues") or 0,
                                "v": ligne.get("nombre_victoire") or 0,
                                "n": ligne.get("nombre_nul") or 0,
                                "d": ligne.get("nombre_defaite") or 0,
                                "sp": ligne.get("nombre_but_marque") or 0,
                                "sc": ligne.get("nombre_but_concede") or 0,
                                "forfaits": ligne.get("nombre_forfaits") or 0,
                                "bonus": ligne.get("total_bonus") or 0,
                                "malus": ligne.get("total_malus") or 0,
                            }
                        )
                    if not lignes:
                        continue
                    libelle = groupe.get("libelle")
                    if not libelle and len(groupes) > 1:
                        libelle = f"Poule n° {rang + 1}"
                    fiche_phase["classements"].append(
                        {"id": groupe.get("id"), "libelle": libelle, "lignes": lignes}
                    )
            fiche_comp["phases"].append(fiche_phase)
        competitions.append(fiche_comp)

    # 3. Tous les matchs de ces competitions (liste paginee)
    dire("Lecture des matchs…")
    filtre = {
        "saison": CONFIG["saison"],
        "disciplines_codes": [CONFIG["discipline"]],
        "sexes": [CONFIG["sexe"]],
        "niveaux": CONFIG["niveaux"],
        "structure_id": None,
        "phase_id": None,
        "competition_ids": [c["id"] for c in competitions],
        "tour": None,
        "poule_id": None,
        "dates": periode,
        "equipe_term": None,
        "order_by": "date_debut",
        "order_by_desc": None,
    }
    matchs = []
    vus = set()
    adresse = "/sportif/synthese/ajax/liste_rencontres"
    pages = 0
    while adresse and pages < 200:
        reponse = site.post(adresse, filtre)
        pages += 1
        for brut in reponse.get("data") or []:
            if brut.get("etat") == "I" or brut.get("id") in vus:
                continue
            vus.add(brut.get("id"))
            infos = brut.get("infosRencontre") or {}
            dom, ext = brut.get("receveur") or {}, brut.get("visiteur") or {}
            for cote in (dom, ext):
                noter_equipe(cote.get("id"), cote.get("libelle"), cote.get("logo"), (cote.get("club") or {}).get("nom"))
            scores = {s.get("equipe_id"): s.get("score") for s in (brut.get("score") or [])}
            poule = brut.get("poule")
            forfait = brut.get("forfait")
            tour = brut.get("tour")
            if isinstance(tour, dict):
                tour = tour.get("tour")
            matchs.append(
                {
                    "id": brut.get("id"),
                    "c": infos.get("competition_id"),
                    "p": infos.get("phase_id"),
                    "tour": tour,
                    "poule": poule.get("id") if isinstance(poule, dict) else poule,
                    "date": date_iso(infos.get("date_rencontre")),
                    "lieu": ((infos.get("lieu_pratique") or {}).get("libelle") or "").strip() or None,
                    # le nom de l'arbitre n'est volontairement pas conserve
                    "dom": dom.get("id"),
                    "ext": ext.get("id"),
                    "dom_txt": brut.get("receveur_libelle"),
                    "ext_txt": brut.get("visiteur_libelle"),
                    "sd": scores.get(dom.get("id")),
                    "se": scores.get(ext.get("id")),
                    "etat": brut.get("etat"),
                    "forfait": bool(forfait),
                }
            )
        adresse = (reponse.get("links") or {}).get("next")
    matchs.sort(key=lambda m: (m["date"] or "9999", m["id"] or 0))
    SECRETS_DE_SESSION[:] = site.secrets()

    return {
        "meta": {
            "genere_le": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "saison": CONFIG["saison"],
            "saison_libelle": saison_libelle,
            "discipline": discipline,
            "discipline_code": CONFIG["discipline"],
            "sexe": SEXES.get(CONFIG["sexe"], CONFIG["sexe"]),
            "sexe_code": CONFIG["sexe"],
            "niveaux": [NIVEAUX.get(n, n) for n in CONFIG["niveaux"]],
            "mon_equipe_id": CONFIG["mon_equipe_id"],
            "ma_competition_id": CONFIG["ma_competition_id"],
            "ma_phase_id": CONFIG["ma_phase_id"],
            "source": f"{BASE}/sportif/synthese/classements",
            "nb_requetes": site.nb_requetes,
        },
        "equipes": {str(k): v for k, v in equipes.items()},
        "competitions": competitions,
        "matchs": matchs,
    }


# --------------------------------------------------------------------------
# Ce qui a le droit de sortir vers la page publiee
# --------------------------------------------------------------------------
# Tout ce que la page contient passe par assainir() : seuls les champs listes
# ici sont gardes, chacun avec un type impose. Un champ inattendu renvoye par
# MySportU (ou present dans un ancien fichier de donnees) est donc ecarte.
SECRETS_DE_SESSION: list[str] = []
LOGO_AUTORISE = re.compile(
    r"^https://gestion\.mysportu\.com/storage/[A-Za-z0-9_\-./]+\.(?:png|jpe?g|gif|webp)$",
    re.IGNORECASE,
)
ADRESSE_MAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
DATE_ISO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")
HORODATAGE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:[+-]\d{2}:\d{2}|Z)?")


def entier(valeur, defaut=None):
    """Un entier, ou la valeur par defaut si ce n'en est pas un."""
    if isinstance(valeur, bool):
        return defaut
    if isinstance(valeur, int):
        return valeur
    if isinstance(valeur, float) and valeur.is_integer():
        return int(valeur)
    if isinstance(valeur, str) and re.fullmatch(r"-?\d{1,9}", valeur.strip()):
        return int(valeur)
    return defaut


def nombre(valeur, defaut=0):
    """Un nombre (les points peuvent etre decimaux), sinon la valeur par defaut."""
    if isinstance(valeur, float) and not valeur.is_integer() and abs(valeur) < 1e6:
        return round(valeur, 2)
    return entier(valeur, defaut)


def texte(valeur, maxi: int = 160):
    """Un texte court, sans caractere de controle ni adresse e-mail."""
    if not isinstance(valeur, str):
        return None
    propre = "".join(c if c.isprintable() else " " for c in valeur)
    propre = ADRESSE_MAIL.sub("[adresse masquée]", propre)
    propre = re.sub(r"\s+", " ", propre).strip()
    return propre[:maxi] or None


def code(valeur, maxi: int = 30):
    """Un identifiant technique du type D_VOLLEY_6X6 ou ZON_INTER."""
    if isinstance(valeur, str) and re.fullmatch(r"[A-Z0-9_]{1,%d}" % maxi, valeur):
        return valeur
    return None


def assainir(d: dict) -> dict:
    """Reconstruit les donnees en ne gardant que les champs attendus."""
    meta = d.get("meta") or {}
    genere = meta.get("genere_le")
    propre = {
        "meta": {
            "genere_le": genere if isinstance(genere, str) and HORODATAGE.fullmatch(genere) else None,
            "saison": entier(meta.get("saison")),
            "saison_libelle": texte(meta.get("saison_libelle"), 20) or "",
            "discipline": texte(meta.get("discipline"), 60) or "",
            "discipline_code": code(meta.get("discipline_code")),
            "sexe": texte(meta.get("sexe"), 20) or "",
            "sexe_code": code(meta.get("sexe_code"), 3),
            "niveaux": [t for t in (texte(n, 30) for n in meta.get("niveaux") or []) if t],
            "mon_equipe_id": entier(meta.get("mon_equipe_id")),
            "ma_competition_id": entier(meta.get("ma_competition_id")),
            "ma_phase_id": entier(meta.get("ma_phase_id")),
            "source": BASE + "/sportif/synthese/classements",
        },
        "equipes": {},
        "competitions": [],
        "matchs": [],
    }
    if meta.get("apercu") is True:
        propre["meta"]["apercu"] = True

    for fiche in (d.get("equipes") or {}).values():
        ident = entier(fiche.get("id"))
        if ident is None:
            continue
        logo = fiche.get("logo")
        propre["equipes"][str(ident)] = {
            "id": ident,
            "nom": texte(fiche.get("nom"), 80) or "Équipe",
            "num": entier(fiche.get("num"), 1),
            "label": texte(fiche.get("label"), 80) or "",
            "complet": texte(fiche.get("complet"), 200) or "",
            "code": texte(fiche.get("code"), 8) or "?",
            "club": texte(fiche.get("club"), 100),
            "logo": logo if isinstance(logo, str) and LOGO_AUTORISE.fullmatch(logo) else None,
        }

    for comp in d.get("competitions") or []:
        ident = entier(comp.get("id"))
        if ident is None:
            continue
        phases = []
        for phase in comp.get("phases") or []:
            pid = entier(phase.get("id"))
            if pid is None:
                continue
            groupes = []
            for groupe in phase.get("classements") or []:
                lignes = []
                for ligne in groupe.get("lignes") or []:
                    equipe = entier(ligne.get("e"))
                    if equipe is None:
                        continue
                    lignes.append(
                        {
                            "e": equipe,
                            "rang": entier(ligne.get("rang")),
                            "pts": nombre(ligne.get("pts")),
                            "j": entier(ligne.get("j"), 0),
                            "v": entier(ligne.get("v"), 0),
                            "n": entier(ligne.get("n"), 0),
                            "d": entier(ligne.get("d"), 0),
                            "sp": entier(ligne.get("sp"), 0),
                            "sc": entier(ligne.get("sc"), 0),
                            "forfaits": entier(ligne.get("forfaits"), 0),
                            "bonus": nombre(ligne.get("bonus")),
                            "malus": nombre(ligne.get("malus")),
                        }
                    )
                if lignes:
                    groupes.append(
                        {"id": entier(groupe.get("id")), "libelle": texte(groupe.get("libelle"), 100), "lignes": lignes}
                    )
            phases.append(
                {
                    "id": pid,
                    "libelle": texte(phase.get("libelle"), 120) or "Phase",
                    "type": code(phase.get("type"), 2),
                    "ordre": entier(phase.get("ordre")),
                    "tours": [
                        {"tour": entier(t.get("tour")), "libelle": texte(t.get("libelle"), 60)}
                        for t in phase.get("tours") or []
                        if isinstance(t, dict)
                    ],
                    "poules": [
                        {"id": entier(p.get("id")), "libelle": texte(p.get("libelle"), 100)}
                        for p in phase.get("poules") or []
                        if isinstance(p, dict)
                    ],
                    "classements": groupes,
                }
            )
        propre["competitions"].append(
            {
                "id": ident,
                "libelle": texte(comp.get("libelle"), 200) or "",
                "zone": texte(comp.get("zone"), 60) or "France",
                "type": texte(comp.get("type"), 30) or "Autres",
                "niveau": texte(comp.get("niveau"), 30) or "",
                "niveau_code": code(comp.get("niveau_code")),
                "organisateur": texte(comp.get("organisateur"), 100) or "",
                "phases": phases,
            }
        )

    for match in d.get("matchs") or []:
        date, etat = match.get("date"), match.get("etat")
        propre["matchs"].append(
            {
                "id": entier(match.get("id")),
                "c": entier(match.get("c")),
                "p": entier(match.get("p")),
                "tour": entier(match.get("tour")),
                "poule": entier(match.get("poule")),
                "date": date if isinstance(date, str) and DATE_ISO.fullmatch(date) else None,
                "lieu": texte(match.get("lieu"), 120),
                "dom": entier(match.get("dom")),
                "ext": entier(match.get("ext")),
                "dom_txt": texte(match.get("dom_txt"), 120),
                "ext_txt": texte(match.get("ext_txt"), 120),
                "sd": entier(match.get("sd")),
                "se": entier(match.get("se")),
                "etat": etat if isinstance(etat, str) and re.fullmatch(r"[A-Z]", etat) else None,
                "forfait": bool(match.get("forfait")),
            }
        )
    return propre


def controler_publication(page: str) -> None:
    """Dernier garde-fou : refuse d'ecrire une page qui contiendrait un secret."""
    trouves = []
    if any(secret in page for secret in SECRETS_DE_SESSION):
        trouves.append("un jeton ou un cookie de session")
    if re.search(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}", page):
        trouves.append("un jeton GitHub")
    chemins = {str(DOSSIER), str(Path.home())}
    chemins |= {c.replace("\\", "\\\\") for c in chemins} | {c.replace("\\", "/") for c in chemins}
    if any(c in page for c in chemins):
        trouves.append("un chemin de fichier de cet ordinateur")
    if '"arbitre"' in page:
        trouves.append("des noms d'arbitres")
    if trouves:
        raise ErreurSite("publication bloquée, la page contiendrait " + ", ".join(trouves))


# --------------------------------------------------------------------------
# Generation de la page
# --------------------------------------------------------------------------
def empreinte(contenu: str) -> str:
    """Empreinte SHA-256 d'un bloc, au format attendu par la politique CSP."""
    return "sha256-" + base64.b64encode(hashlib.sha256(contenu.encode("utf-8")).digest()).decode("ascii")


def appliquer_reglages(donnees: dict) -> None:
    """Recalcule les noms affiches et reprend les reglages actuels, pour qu'un
    changement d'alias ou d'equipe soit pris en compte meme avec --cache."""
    discipline = donnees["meta"].get("discipline") or "Volley 6X6"
    for fiche in donnees["equipes"].values():
        morceaux = decouper_nom(fiche.get("complet") or fiche.get("nom") or "", discipline)
        alias = CONFIG["alias"].get(fiche["id"]) or CONFIG["alias"].get(str(fiche["id"]))
        fiche["nom"] = texte(alias or morceaux["ecole"], 80) or "Équipe"
        fiche["num"] = morceaux["num"]
        fiche["label"] = texte(morceaux["label"], 80) or ""
        fiche["code"] = abreger(fiche["nom"])
    for cle in ("mon_equipe_id", "ma_competition_id", "ma_phase_id"):
        donnees["meta"][cle] = entier(CONFIG[cle])


def generer(donnees: dict, sortie: Path) -> dict:
    """Ecrit la page et renvoie les donnees telles qu'elles sont publiees."""
    if not MODELE.exists():
        raise ErreurSite(f"fichier modèle introuvable : {MODELE.name}")
    modele = MODELE.read_text(encoding="utf-8")
    for repere in ("__DONNEES__", "__CSP__"):
        if modele.count(repere) != 1:
            raise ErreurSite(f"le modèle doit contenir une fois le repère {repere}")
    donnees = assainir(donnees)
    appliquer_reglages(donnees)

    # Les donnees sont du JSON inerte. Aucun < > & n'y reste en clair, donc
    # rien de ce que renvoie MySportU ne peut fermer la balise ni en ouvrir une.
    brut = json.dumps(donnees, ensure_ascii=False, separators=(",", ":"))
    for caractere, echappe in (
        ("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026"), (" ", "\\u2028"), (" ", "\\u2029"),
    ):
        brut = brut.replace(caractere, echappe)
    page = modele.replace("__DONNEES__", brut)

    # Politique de securite : seuls le script et la feuille de style du modele,
    # reconnus par leur empreinte, ont le droit de s'executer. Un script
    # injecte, un attribut onclick ou un style en ligne seraient ignores.
    scripts = re.findall(r"<script>(.*?)</script>", page, flags=re.DOTALL)
    styles = re.findall(r"<style>(.*?)</style>", page, flags=re.DOTALL)
    if len(scripts) != 1 or len(styles) != 1:
        raise ErreurSite("le modèle doit contenir un seul bloc <script> et un seul bloc <style>")
    politique = "; ".join(
        [
            "default-src 'none'",
            f"script-src '{empreinte(scripts[0])}'",
            f"style-src '{empreinte(styles[0])}'",
            "img-src https://gestion.mysportu.com",
            "base-uri 'none'",
            "form-action 'none'",
        ]
    )
    page = page.replace("__CSP__", politique)

    controler_publication(page)
    sortie.parent.mkdir(parents=True, exist_ok=True)
    with open(sortie, "w", encoding="utf-8", newline="\n") as fichier:
        fichier.write(page)
    return donnees


def main() -> int:
    for flux in (sys.stdout, sys.stderr):
        try:
            flux.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    analyseur = argparse.ArgumentParser(description="Tableau de bord volley FFSU")
    analyseur.add_argument("--no-open", action="store_true", help="ne pas ouvrir la page à la fin")
    analyseur.add_argument("--cache", action="store_true", help="régénérer la page depuis les dernières données, sans réseau")
    analyseur.add_argument("--niveaux", help="niveaux à balayer, séparés par des virgules (ex. ZON_INTER,FED)")
    analyseur.add_argument("--sortie", type=Path, default=SORTIE, help="fichier HTML à écrire")
    options = analyseur.parse_args()
    if options.niveaux:
        CONFIG["niveaux"] = [n.strip().upper() for n in options.niveaux.split(",") if n.strip()]

    try:
        if options.cache:
            if not CACHE.exists():
                raise ErreurSite("pas encore de données enregistrées : lance le script sans --cache")
            donnees = assainir(json.loads(CACHE.read_text(encoding="utf-8")))
            dire("Page régénérée depuis les données enregistrées.")
        else:
            donnees = assainir(collecter())
        # le fichier de donnees ne garde lui aussi que les champs autorises
        CACHE.write_text(json.dumps(donnees, ensure_ascii=False, indent=1), encoding="utf-8")
        donnees = generer(donnees, options.sortie)
    except ErreurSite as erreur:
        dire(f"\nÉchec : {erreur}")
        if SORTIE.exists():
            dire("La page précédente est conservée telle quelle.")
        return 1

    nb_phases = sum(len(c["phases"]) for c in donnees["competitions"])
    joues = sum(1 for m in donnees["matchs"] if m["etat"] == "T")
    dire(
        f"\nOK : {len(donnees['competitions'])} compétitions, {nb_phases} phases, "
        f"{len(donnees['equipes'])} équipes, {len(donnees['matchs'])} matchs dont {joues} joués."
    )
    dire(f"Page écrite : {options.sortie}")
    if not options.no_open:
        webbrowser.open(options.sortie.resolve().as_uri())
    return 0


if __name__ == "__main__":
    sys.exit(main())
